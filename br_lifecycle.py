"""BR gameplay gating and controlled-squad cleanup; no network or clock reads.

107's first-varint subject follows the existing ff_match.on_down handler. The
supplied decoded PC2 subsets contain no 107, so that death-prefix interpretation
is source-derived, not independently established by those captures. Exact
live identity matching is mandatory; a short slot alone is never a death ID.
"""
import asyncio
import math
import threading

import br_lifecycle_config as config

LOCAL_SQUAD_DEATH_REASON = "local_squad_death_107"


def _seconds(value, name, *, positive=False):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{name} must be finite seconds")
    result = float(value)
    if not math.isfinite(result) or result < 0 or (positive and result == 0):
        raise ValueError(f"{name} must be finite " + ("positive" if positive else "nonnegative") + " seconds")
    return result


def next_br_requeue_delay(rng):
    low = _seconds(config.BR_REQUEUE_MIN_DELAY_SECONDS, "BR_REQUEUE_MIN_DELAY_SECONDS", positive=True)
    high = _seconds(config.BR_REQUEUE_MAX_DELAY_SECONDS, "BR_REQUEUE_MAX_DELAY_SECONDS", positive=True)
    if high < low:
        raise ValueError("BR requeue maximum must not be less than its minimum")
    return rng.uniform(low, high)


def read_subject_id(body):
    """Read only the existing source-declared leading unsigned subject field.

    Do not claim that the remaining payload has been decoded or that a 107
    establishes permanent elimination rather than a death/down-like signal.
    """
    if not isinstance(body, (bytes, bytearray)):
        return None
    value = 0
    for index, byte in enumerate(body[:10]):
        value |= (byte & 127) << (7 * index)
        if not byte & 128:
            if not 0 < value < (1 << 64):
                return None
            if index + 1 != max(1, (value.bit_length() + 6) // 7):
                return None
            return value
    return None


class GameplayGate:
    """Epoch tickets are thread-readable; mutation/run/cleanup are loop-owned.

    Pausing cancels child encode/send operations while preserving the movement owner.
    A queued movement ticket from before death stays invalid after revival.
    """
    def __init__(self):
        self._lock = threading.Lock()
        self._blocked = False
        self._closed = False
        self._epoch = 0
        self._pending = {}

    def ticket(self):
        with self._lock:
            return None if self._blocked or self._closed else self._epoch

    def valid(self, ticket):
        with self._lock:
            return (ticket is not None and not self._blocked and not self._closed
                    and ticket == self._epoch)

    def _cancel_pending(self):
        for task, marker in tuple(self._pending.items()):
            marker["gate_cancelled"] = True
            task.cancel()

    def pause(self):
        with self._lock:
            if not self._blocked:
                self._epoch += 1
            self._blocked = True
        self._cancel_pending()

    def resume(self):
        with self._lock:
            if self._closed:
                return False
            if self._blocked:
                self._epoch += 1
            self._blocked = False
            return True

    def close(self):
        with self._lock:
            self._epoch += 1
            self._blocked = self._closed = True
        self._cancel_pending()

    async def run(self, ticket, operation):
        if not self.valid(ticket):
            return False
        marker = {"gate_cancelled": False}

        async def invoke():
            if not self.valid(ticket):
                return False
            return await operation()

        task = asyncio.create_task(invoke())
        self._pending[task] = marker
        try:
            return bool(await task)
        except asyncio.CancelledError:
            parent = asyncio.current_task()
            if marker["gate_cancelled"] and not parent.cancelling():
                return False
            raise
        finally:
            self._pending.pop(task, None)

    async def wait_idle(self):
        pending = tuple(self._pending)
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)


class BrSessionLife:
    """Account-local identity/death state. A fresh position does not undo death."""
    def __init__(self, account_id):
        self.account_id = int(account_id)
        self.join_identity = None
        self.echo_identity = None
        self.inactive_107 = False
        self.knocked = False
        self.awaiting_fresh_state = True
        self.gate = GameplayGate()
        self.gate.pause()

    def learn_join(self, uid, full_id):
        if uid == self.account_id and type(full_id) is int and 0 < full_id < (1 << 64):
            self.join_identity = full_id

    def learn_echo_slot(self, slot):
        if type(slot) is int and 0 <= slot <= 255:
            # Same identity as this build's C2S-2001 encoder; independently
            # observed for all ten supplied BR PC2 capture subsets.
            self.echo_identity = (1 << 24) | slot

    def is_self(self, subject):
        return (subject is not None and
                subject in {self.join_identity, self.echo_identity})

    def death_107(self):
        changed = not self.inactive_107
        self.inactive_107 = True
        self.awaiting_fresh_state = True
        self.gate.pause()
        return changed

    def knock(self):
        self.knocked = True
        self.awaiting_fresh_state = True
        self.gate.pause()

    def revive(self):
        changed = self.inactive_107 or self.knocked
        self.inactive_107 = self.knocked = False
        # Do not send from the pre-death snapshot. Cmd 393 permits a fresh
        # self-state to reopen gameplay; it does not reopen it by itself.
        self.awaiting_fresh_state = True
        self.gate.pause()
        return changed

    def fresh_self_state(self):
        if self.inactive_107 or self.knocked:
            return False
        self.awaiting_fresh_state = False
        return self.gate.resume()


class BrSquadLifecycle:
    """Monotonic local quorum, not a server-wide match-end detector."""
    def __init__(self, account_ids, *, early=None, grace_seconds=None):
        self.expected = frozenset(int(uid) for uid in account_ids)
        if not self.expected or any(uid <= 0 for uid in self.expected):
            raise ValueError("BR lifecycle requires controlled account IDs")
        self.early = config.EARLY_REQUEUE_ON_ALL_SELF_107 if early is None else early
        if type(self.early) is not bool:
            raise ValueError("EARLY_REQUEUE_ON_ALL_SELF_107 must be boolean")
        self.grace = _seconds(config.SQUAD_DEATH_GRACE_SECONDS if grace_seconds is None else grace_seconds,
                              "SQUAD_DEATH_GRACE_SECONDS")
        self.members = {uid: {"seen": False, "dead": False, "ended": None} for uid in self.expected}
        self.all_inactive_since = None
        self.closing = False

    def _refresh(self, now):
        if self.closing:
            return
        def inactive(member):
            if member["ended"] == "match_end_103":
                return True
            return member["seen"] and (member["dead"] or member["ended"] in ("udp_disconnect", "udp_inactive"))
        if all(inactive(member) for member in self.members.values()):
            if self.all_inactive_since is None:
                self.all_inactive_since = float(now)
        else:
            self.all_inactive_since = None

    def seen(self, account_id, now):
        self.members[account_id]["seen"] = True
        self._refresh(now)

    def dead_107(self, account_id, now):
        self.members[account_id]["dead"] = True
        self._refresh(now)

    def revived(self, account_id, now):
        if self.closing or self.members[account_id]["ended"] is not None:
            return False
        self.members[account_id]["dead"] = False
        self._refresh(now)
        return True

    def ended(self, account_id, reason, now):
        self.members[account_id]["ended"] = reason
        self._refresh(now)

    def should_close(self, now):
        if (self.early and self.all_inactive_since is not None
                and now >= self.all_inactive_since + self.grace):
            self.closing = True
        return self.closing

    def receive_timeout(self, now, default=1.5):
        if self.early and self.all_inactive_since is not None:
            return max(0.05, min(default, self.all_inactive_since + self.grace - now))
        return default
