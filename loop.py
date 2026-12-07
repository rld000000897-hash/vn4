# -*- coding: utf-8 -*-
"""
Concurrent BR Match Engine (Multi-Match Parallel Starter & Manager)
Logic:
  - TCP Lobby loop runs independently from background UDP play_game tasks.
  - On match found -> spawn play_game() via asyncio.create_task() without awaiting.
  - Close TCP, wait NEW_MATCH_DELAY, reconnect immediately for the next match.
  - Respects MAX_CONCURRENT_MATCHES (0 = unlimited) with peer synchronization.
  - Safely cleans up background tasks on shutdown or fatal/cache-expired exits.
"""

import asyncio
import time
from typing import Dict, List, Optional, Callable, Awaitable, Any

# =========================== CONFIG ===========================
START_MATCH_INTERVAL   = 0.8     # Search packet interval (seconds)
NEW_MATCH_DELAY        = 0.05    # ম্যাচ পাওয়ার পর পরের ম্যাচের জন্য TCP রিকানেক্ট ডিলে
MAX_CONCURRENT_MATCHES = 0       # 0 = আনলিমিটেড প্যারালাল ম্যাচ; >0 = প্রতি অ্যাকাউন্টে সর্বোচ্চ ম্যাচ লিমিট
MAX_MATCH_DURATION     = 1500    # একটি ম্যাচ সর্বোচ্চ কত সেকেন্ড চলবে (25 mins)
MATCH_IDLE_TIMEOUT     = 120.0   # UDP idle timeout (seconds)
MATCH_SEARCH_TIMEOUT   = 45.0    # ম্যাচ না পেলে রিস্টার্ট টাইমআউট
MATCH_WATCHDOG_CHECK   = 15.0

TEAM_MODE              = True
TEAM_BOTS              = 4
TEAM_SIZE              = 4
TEAM_READY_DELAY       = 0.15
TEAM_CREATE_WAIT       = 0.35
TEAM_INVITE_CYCLE_WAIT = 0.35
TEAM_INVITE_MAX_TIME   = 20.0
TEAM_FINAL_WAIT        = 0.15
TEAM_MEMBER_START_DELAY = 0.20

# =========================== MATCH COUNTER ===========================
_match_counters: Dict[str, int] = {}
_match_counter_lock = asyncio.Lock()


async def inc_match(uid: str) -> int:
    async with _match_counter_lock:
        _match_counters[uid] = _match_counters.get(uid, 0) + 1
        return _match_counters[uid]


async def dec_match(uid: str) -> int:
    async with _match_counter_lock:
        if uid in _match_counters and _match_counters[uid] > 0:
            _match_counters[uid] -= 1
        return _match_counters.get(uid, 0)


async def get_match_count(uid: str) -> int:
    async with _match_counter_lock:
        return _match_counters.get(uid, 0)


async def get_total_match_count() -> int:
    async with _match_counter_lock:
        return sum(_match_counters.values())


# =========================== SQUAD / TEAM STATE ===========================
def _new_team_state() -> dict:
    return {
        "peers": {},
        "known_uids": set(),
        "fixed_leader": None,
        "leader_uid": None,
        "team_code": None,
        "pk_code": None,
        "searching": False,
        "search_started_at": None,
        "epoch": 0,
        "members": set(),
        "confirmed_members": set(),
        "last_accept": {},
        "members_lock": asyncio.Lock(),
        "lock": asyncio.Lock(),
    }


_team_states: Dict[str, dict] = {"default": _new_team_state()}


def get_team_state(group_id: Optional[str] = None) -> dict:
    gid = str(group_id or "default")
    if gid not in _team_states:
        _team_states[gid] = _new_team_state()
    return _team_states[gid]


async def trigger_squad_restart(ts: dict, reason: str = "Squad restart"):
    async with ts["lock"]:
        ts["epoch"] = int(ts.get("epoch", 0)) + 1
        ts["searching"] = False
        ts["search_started_at"] = None
        ts["team_code"] = None
        ts["pk_code"] = None
        ts["last_accept"] = {}
        if ts.get("fixed_leader"):
            ts["leader_uid"] = ts["fixed_leader"]
    await team_member_reset(keep_leader=False, ts=ts)
    print(f"[SQUAD] {reason} (cycle #{ts['epoch']})")


async def team_member_join(uid: str, ts: dict, confirmed: bool = False) -> int:
    uid = str(uid)
    async with ts["members_lock"]:
        ts["members"].add(uid)
        if confirmed:
            ts.setdefault("confirmed_members", set()).add(uid)
        return len(ts["members"])


async def team_member_leave(uid: str, ts: dict):
    uid = str(uid)
    async with ts["members_lock"]:
        ts["members"].discard(uid)
        ts.setdefault("confirmed_members", set()).discard(uid)
        async def team_member_count(ts: dict) -> int:
    async with ts["members_lock"]:
        return len(ts["members"])


async def team_member_reset(keep_leader: bool = True, ts: Optional[dict] = None):
    if ts is None:
        return
    async with ts["members_lock"]:
        ts["members"].clear()
        ts.setdefault("confirmed_members", set()).clear()
        if keep_leader and ts.get("leader_uid"):
            ts["members"].add(ts["leader_uid"])
            ts["confirmed_members"].add(ts["leader_uid"])


# =========================== BACKGROUND UDP MATCH WORKER ===========================
async def play_game(
    match_info: dict,
    account_id: str,
    match_index: int,
    on_match_complete: Optional[Callable[[], Awaitable[None]]] = None,
):
    """
    প্রতিটি ম্যাচ ব্যাকগ্রাউন্ডে আলাদা asyncio Task হিসেবে চলে।
    TCP লবি কানেকশন বন্ধ হয়ে গেলেও এই টাস্ক ম্যাচ শেষ না হওয়া পর্যন্ত চলতে থাকে।
    """
    t0 = time.time()
    last_activity = t0
    completed = False
    uid_str = str(account_id)

    try:
        print(f"🚀 [MATCH #{match_index}] Started for {uid_str} -> {match_info.get('server_ip_port')}")

        # TODO: এখানে আপনার আসল UDP handshake, recvfrom, keepalive ও auto_move_loop যুক্ত করুন
        while True:
            elapsed = time.time() - t0
            if elapsed > MAX_MATCH_DURATION:
                print(f"⏱️ [MATCH #{match_index}] Max duration reached ({MAX_MATCH_DURATION}s)")
                break

            # সিমুলেশন/অপেক্ষা (আপনার আসল কোডে এখানে sock_recvfrom ও প্যাকেট প্রসেসিং থাকবে)
            await asyncio.sleep(1.0)

            # উদাহরণ: সার্ভার থেকে ম্যাচ শেষ সিগন্যাল (cmd 103/107) অথবা UDP idle হলে:
            if (time.time() - last_activity) > MATCH_IDLE_TIMEOUT:
                completed = True
                break

    except asyncio.CancelledError:
        print(f"🛑 [MATCH #{match_index}] Cancelled for {uid_str}")
        raise
    except Exception as e:
        print(f"❌ [MATCH #{match_index}] Error for {uid_str}: {e}")
    finally:
        if completed and on_match_complete:
            asyncio.create_task(on_match_complete())

        # সকেট ও সাব-টাস্ক ক্লিনআপ করার পর কাউন্টার ১ কমানো হবে
        remaining = await dec_match(uid_str)
        total_live = await get_total_match_count()
        cap_txt = f"{remaining}/{MAX_CONCURRENT_MATCHES}" if MAX_CONCURRENT_MATCHES > 0 else f"{remaining} live"
        status = "Complete" if completed else "Closed"
        print(f"✅ [MATCH #{match_index}] {status} | UID: {uid_str} | Active: {cap_txt} | Total Live: {total_live}")


# =========================== PARALLEL MATCH ENGINE ===========================
async def run_concurrent_match_loop(
    uid_str: str,
    group_id: Optional[str] = None,
    max_reconnects: int = 10,
    is_paused: Callable[[str], bool] = lambda _u: False,
):
    """
    মূল ইঞ্জিন:
      1. TCP লবিতে কানেক্ট থাকে ও স্কোয়াড বানায়।
      2. ম্যাচ পেলে play_game() টাস্ক ব্যাকগ্রাউন্ডে ছেড়ে দেয় (play_matches লিস্টে রাখে)।
      3. TCP বন্ধ করে NEW_MATCH_DELAY (0.05s) পর আবার নতুন ম্যাচের জন্য লুপে ঢোকে।
    """
    ts = get_team_state(group_id)
    play_matches: List[asyncio.Task] = []  # <-- বাইরের লুপের বাইরে, তাই রিকানেক্টেও হারায় না
    reconnects = 0
    _team_active = {"flag": True}
    _search_started_at = {"t": None}

    async def cleanup_all_matches():
        for m in play_matches:
            if not m.done():
                m.cancel()
        if play_matches:
            await asyncio.gather(*play_matches, return_exceptions=True)
        play_matches.clear()

    async def on_match_complete_cb():
        # TODO: ম্যাচ শেষে EXP / Glory / Profile রিফ্রেশ লজিক এখানে দিন
        pass

    async def _team_coordinator(my_epoch: int):
        try:
            # ১) স্কোয়াডের সব বট (TEAM_BOTS) অনলাইন হওয়া পর্যন্ত অপেক্ষা
            while _team_active["flag"]:
                if is_paused(uid_str) or ts.get("epoch") != my_epoch:
                    return
                async with ts["lock"]:
                    n = len(ts["peers"])
                    is_leader = (ts["leader_uid"] == uid_str)
                if is_leader and n >= TEAM_BOTS:
                    break
                await asyncio.sleep(0.4 if is_leader else 1.0)

            # ২) MAX_CONCURRENT_MATCHES > 0 হলে লিমিট গেট + পেয়ার সিঙ্ক (4s wait)
            while MAX_CONCURRENT_MATCHES > 0 and _team_active["flag"] and ts.get("epoch") == my_epoch:
                if is_paused(uid_str):
                    return
                async with ts["lock"]:
                    is_leader = (ts["leader_uid"] == uid_str)
                if not is_leader:
                    await asyncio.sleep(1.5)
                    continue

                active_cnt = await get_match_count(uid_str)
                if active_cnt < MAX_CONCURRENT_MATCHES:
                    # স্কোয়াডের বাকি সদস্যদের ম্যাচ কাউন্টও লিমিটের নিচে নামা পর্যন্ত সর্বোচ্চ ৪ সেকেন্ড অপেক্ষা
                    sync_end = time.time() + 4.0
                    while _team_active["flag"] and ts.get("epoch") == my_epoch and time.time() < sync_end:
                        async with ts["lock"]:
                            peer_ids = [p for p in ts["peers"].keys() if p != uid_str]
                        if not peer_ids:
                            break
                        all_ready = True
                        for p in peer_ids:
                            if (await get_match_count(p)) >= MAX_CONCURRENT_MATCHES:
                                all_ready = False
                                break
                        if all_ready:
                            break
                        await asyncio.sleep(0.4)
                    break
                await asyncio.sleep(2.0)

            if not _team_active["flag"] or ts.get("epoch") != my_epoch:
                return

            # ৩) টিম তৈরি ও ইনভাইট লুপ (TODO: create_team + invite_player_in_team প্যাকেট পাঠান)
            await asyncio.sleep(TEAM_READY_DELAY)
            await team_member_reset(keep_leader=False, ts=ts)
            await team_member_join(uid_str, ts=ts, confirmed=True)
            await asyncio.sleep(TEAM_CREATE_WAIT)

            invite_start = time.time()
            while time.time() - invite_start < TEAM_INVITE_MAX_TIME:
                if not _team_active["flag"] or ts.get("epoch") != my_epoch or is_paused(uid_str):
                    break
                if await team_member_count(ts) >= TEAM_SIZE:
                    break
                # TODO: টিমের বাকি মেম্বারদের ইনভাইট পাঠান
                await asyncio.sleep(TEAM_INVITE_CYCLE_WAIT)

            if await team_member_count(ts) < TEAM_SIZE:
                if _team_active["flag"] and ts.get("epoch") == my_epoch:
                    await trigger_squad_restart(ts, "Incomplete squad -> auto-rebuilding")
                return

            # ৪) ফুল স্কোয়াড (4/4) হওয়ার পর ম্যাচ সার্চ লুপ
            await asyncio.sleep(TEAM_FINAL_WAIT)
            while _team_active["flag"] and ts.get("epoch") == my_epoch:
                if is_paused(uid_str):
                    break
                if MAX_CONCURRENT_MATCHES > 0 and await get_match_count(uid_str) >= MAX_CONCURRENT_MATCHES:
                    _search_started_at["t"] = None
                    await asyncio.sleep(2.5)
                    continue
                if await team_member_count(ts) < TEAM_SIZE:
                    await asyncio.sleep(2.0)
                    continue

                # TODO: ready_for_game + start_match_team প্যাকেট পাঠান
                now_s = asyncio.get_running_loop().time()
                if _search_started_at["t"] is None:
                    _search_started_at["t"] = now_s
                async with ts["lock"]:
                    ts["searching"] = True
                    if ts.get("search_started_at") is None:
                        ts["search_started_at"] = now_s
                       await asyncio.sleep(START_MATCH_INTERVAL)

        except asyncio.CancelledError:
            raise
        except Exception as e:
            print(f"[SQUAD] coordinator error: {e}")

    async def _member_match_trigger(my_epoch: int):
        try:
            await asyncio.sleep(TEAM_READY_DELAY + TEAM_MEMBER_START_DELAY)
            while _team_active["flag"] and ts.get("epoch") == my_epoch:
                if is_paused(uid_str):
                    break
                async with ts["lock"]:
                    is_ldr = (ts["leader_uid"] == uid_str)
                if is_ldr:
                    await asyncio.sleep(1.5)
                    continue
                if MAX_CONCURRENT_MATCHES > 0 and await get_match_count(uid_str) >= MAX_CONCURRENT_MATCHES:
                    _search_started_at["t"] = None
                    await asyncio.sleep(2.0)
                    continue
                if await team_member_count(ts) < TEAM_SIZE:
                    await asyncio.sleep(0.35)
                    continue

                # TODO: মেম্বার হিসেবে ready_for_game প্যাকেট পাঠান
                if _search_started_at["t"] is None:
                    _search_started_at["t"] = asyncio.get_running_loop().time()
                await asyncio.sleep(START_MATCH_INTERVAL)
        except asyncio.CancelledError:
            raise

    # =========================== OUTER TCP RECONNECT LOOP ===========================
    try:
        while True:
            team_coord_task = None
            member_trigger_task = None
            writer = None
            try:
                if is_paused(uid_str):
                    await asyncio.sleep(2.0)
                    continue

                # TODO: এখানে ফ্রেশ টোকেন/ক্যাশ চেক ও asyncio.open_connection(ip, port) করুন
                # কানেক্ট না হলে বা ক্যাশ এক্সপায়ার্ড হলে: raise ConnectionError("Cache expired")

                async with ts["lock"]:
                    my_epoch = int(ts.get("epoch", 0))
                    ts["peers"][uid_str] = {"writer": writer}
                    ts.setdefault("known_uids", set()).add(uid_str)
                    if len(ts["known_uids"]) >= TEAM_BOTS:
                        ts["fixed_leader"] = min(ts["known_uids"])
                        ts["leader_uid"] = ts["fixed_leader"]
                    elif ts.get("fixed_leader"):
                        ts["leader_uid"] = ts["fixed_leader"]
                    elif ts["leader_uid"] is None or uid_str < str(ts["leader_uid"]):
                        ts["leader_uid"] = uid_str

                _search_started_at["t"] = None
                connection_start_time = asyncio.get_running_loop().time()
                last_watchdog_check = connection_start_time

                if TEAM_MODE:
                    team_coord_task = asyncio.create_task(_team_coordinator(my_epoch))
                    member_trigger_task = asyncio.create_task(_member_match_trigger(my_epoch))
                else:
                    # TODO: Solo BR সার্চ প্যাকেট পাঠান
                    _search_started_at["t"] = asyncio.get_running_loop().time()

                # =========================== INNER TCP RECV LOOP ===========================
                while True:
                    if TEAM_MODE and int(ts.get("epoch", 0)) != my_epoch:
                        raise ConnectionError("Squad cycle restart")

                    # শেষ হয়ে যাওয়া ম্যাচ টাস্ক লিস্ট থেকে পরিষ্কার রাখা
                    play_matches[:] = [m for m in play_matches if not m.done()]
                    active = await get_match_count(uid_str)

                    holding_max = (MAX_CONCURRENT_MATCHES > 0 and active >= MAX_CONCURRENT_MATCHES)
                    forming_team = (TEAM_MODE and await team_member_count(ts) < TEAM_SIZE)
                    now = asyncio.get_running_loop().time()
                    waiting_peers = (TEAM_MODE and len(ts["peers"]) < TEAM_BOTS)
                    if holding_max or waiting_peers:
                        connection_start_time = now
                        last_watchdog_check = now
                    elif (not forming_team) and (_search_started_at["t"] is not None):
                        if now - last_watchdog_check >= MATCH_WATCHDOG_CHECK:
                            last_watchdog_check = now
                            if (now - _search_started_at["t"]) >= MATCH_SEARCH_TIMEOUT:
                                await trigger_squad_restart(ts, f"No match in {int(MATCH_SEARCH_TIMEOUT)}s")
                                raise ConnectionError("Search timeout - restart")

                    # TODO: এখানে reader থেকে পরের ফ্রেম পড়ুন (_read_next_frame)
                    # ফ্রেম পড়ার পর যদি ম্যাচ পাওয়া যায় (যেমন 0300 & len >= 150):
                    match_found = False  # <-- আপনার ফ্রেম পার্সার থেকে True/False সেট হবে
                    match_info = {}      # <-- {'server_ip_port': ..., 'token': ..., 'udp_key': ..., 'match_code': ...}

                    if match_found:
                        # লিমিটের ঠিক আগ মুহূর্তে ডাবল-ম্যাচ এড়াতে অ্যাডিশনাল গার্ড
                        if MAX_CONCURRENT_MATCHES > 0 and await get_match_count(uid_str) >= MAX_CONCURRENT_MATCHES:
                            await asyncio.sleep(0.5)
                            continue

                        async with ts["lock"]:
                            ts["searching"] = False
                            ts["search_started_at"] = None
                        _search_started_at["t"] = None

                        for tk in (team_coord_task, member_trigger_task):
                            if tk and not tk.done():
                                tk.cancel()
                                try:
                                    await tk
                                except asyncio.CancelledError:
                                    pass
                        team_coord_task = member_trigger_task = None
                        _team_active["flag"] = False

                        # ম্যাচ কাউন্টার বাড়িয়ে ব্যাকগ্রাউন্ডে নতুন ম্যাচ টাস্ক স্টার্ট
                        match_index = await inc_match(uid_str)
                        new_match = asyncio.create_task(
                            play_game(
                                match_info=match_info,
                                account_id=uid_str,
                                match_index=match_index,
                                on_match_complete=on_match_complete_cb,
                            )
                        )
                        play_matches.append(new_match)

                        # বর্তমান স্কোয়াড ও TCP কানেকশন ছেড়ে সাথে সাথে পরের ম্যাচের প্রস্তুতি
                        async with ts["lock"]:
                            ts["peers"].pop(uid_str, None)
                        await team_member_leave(uid_str, ts=ts)
                        if writer:
                            try:
                                writer.close()
                                await asyncio.wait_for(writer.wait_closed(), timeout=0.3)
                            except Exception:
                                pass

                        await asyncio.sleep(NEW_MATCH_DELAY)
                        reconnects = 0
                        break  # <-- inner loop break করে outer loop-এ নতুন TCP কানেকশন নেয়

                    await asyncio.sleep(0.05)

            except asyncio.CancelledError:
                await cleanup_all_matches()
                raise
            except Exception as e:
                err_s = str(e)
                play_matches[:] = [m for m in play_matches if not m.done()]
                if "Cache expired" in err_s:
                # [FIX] ক্যাশ এক্সপায়ার্ড হয়ে রি-লগইনে যাওয়ার আগে orphaned টাস্ক ক্লিনআপ
                    await cleanup_all_matches()
                    break
                reconnects += 1
                if reconnects > max_reconnects:
                    reconnects = 0
                    await asyncio.sleep(3.0)
                else:
                    await asyncio.sleep(min(reconnects * 0.5, 2.0))
            finally:
                _team_active["flag"] = False
                for tk in (team_coord_task, member_trigger_task):
                    if tk and not tk.done():
                        tk.cancel()
                        try:
                            await tk
                        except (asyncio.CancelledError, Exception):
                            pass
                if writer:
                    try:
                        writer.close()
                        await writer.wait_closed()
                    except Exception:
                        pass
                async with ts["lock"]:
                    ts["peers"].pop(uid_str, None)
                    if not ts.get("fixed_leader") and ts.get("leader_uid") == uid_str:
                        ts["leader_uid"] = min(ts["peers"].keys()) if ts["peers"] else None
                await team_member_leave(uid_str, ts=ts)
                _team_active["flag"] = True
    except asyncio.CancelledError:
        await cleanup_all_matches()
        raise


# =========================== RUNNER ===========================
async def main():
    accounts = ["bot_1", "bot_2", "bot_3", "bot_4"]
    workers = [
        asyncio.create_task(run_concurrent_match_loop(uid, group_id="squad_1"))
        for uid in accounts
    ]
    try:
        await asyncio.gather(*workers)
    except (KeyboardInterrupt, asyncio.CancelledError):
        for w in workers:
            w.cancel()
        await asyncio.gather(*workers, return_exceptions=True)


if name == "main":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print("Stopped.")