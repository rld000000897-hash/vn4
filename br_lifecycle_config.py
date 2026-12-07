"""BR-only local cleanup policy. No server cooldown/end-time claims."""

# Movement always pauses for an identity-matched self cmd-107 marker.
# Optional early local teardown: every controlled account must have matched
# its OWN cmd 107 (or already closed with end/disconnect evidence). This is
# not proof of global match end. False keeps waiting for normal end markers.
EARLY_REQUEUE_ON_ALL_SELF_107 = True

# A local grace for end/revive markers after the whole controlled squad is
# inactive. Heartbeats/position echoes do not restart this clock.
SQUAD_DEATH_GRACE_SECONDS = 2.0

# Delay only AFTER all prior local sessions/threads have finished cleanup.
# Failed-attempt retries (5 s), login and CS timing are unchanged.
BR_REQUEUE_MIN_DELAY_SECONDS = 1.0
BR_REQUEUE_MAX_DELAY_SECONDS = 2.0

# Existing receive inactivity / session safety bounds, now monotonic and
# checked even while rejected packets keep sock_recvfrom busy. These are
# LOCAL cleanup/retry policies, not server match-end signals. Valid traffic
# (including pings) still refreshes receive activity, as in the reference.
UDP_IDLE_TIMEOUT_SECONDS = 150.0
MAX_SESSION_SECONDS = 3000.0

# Redacted waiting summary goes to udp_logs.txt only, not the terminal.
# 0 disables periodic reports; the final summary is still written.
# Header-only candidate counts are diagnostic, not decoded death/end events.
END_STATUS_INTERVAL_SECONDS = 30.0
