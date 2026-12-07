"""MIDxCYBERZONE — standalone BR RANK frontend."""
import asyncio
from asyncio import create_task as _create_task, gather as _gather, shield as _shield
import json
import os
import random
import signal
import subprocess
import sys
import shutil
import textwrap
import importlib
import importlib.metadata
import importlib.util
import hashlib
import uuid
from pathlib import Path
from device_profiles import PROFILES, DEFAULT_REPORTED_IP

os.environ.setdefault('PROTOCOL_BUFFERS_PYTHON_IMPLEMENTATION','python')
ROOT=Path(__file__).resolve().parent
os.chdir(ROOT)

# Distribution names and import names differ for some dependencies.
_REQUIREMENT_MODULES = {
    'httpx': 'httpx',
    'google-play-scraper': 'google_play_scraper',
    'pycryptodome': 'Crypto',
    'protobuf-decoder': 'protobuf_decoder',
    'protobuf': 'google.protobuf',
    'requests': 'requests',
    'aiohttp': 'aiohttp',
    'urllib3': 'urllib3',
}


def _missing_requirements(requirements_file):
    """Check the unpinned distributions listed in this project's requirements file."""
    missing = []
    for raw in requirements_file.read_text(encoding='utf-8').splitlines():
        name = raw.strip()
        if not name or name.startswith('#'):
            continue
        if name not in _REQUIREMENT_MODULES:
            raise ValueError(f'Unsupported requirement entry: {name}')
        try:
            importlib.metadata.version(name)
            spec = importlib.util.find_spec(_REQUIREMENT_MODULES[name])
        except (importlib.metadata.PackageNotFoundError, ImportError, ModuleNotFoundError, ValueError):
            spec = None
        if spec is None:
            missing.append(name)
    return missing


def ensure_requirements():
    requirements_file = ROOT / 'requirements.txt'
    missing = _missing_requirements(requirements_file)
    if not missing:
        return
    print('  Missing requirements: ' + ', '.join(missing), flush=True)
    print('  Installing requirements for this Python interpreter...', flush=True)
    pip_bootstrap = ("import google_dns, runpy; google_dns.install(); "
                     "runpy.run_module('pip', run_name='__main__')")
    subprocess.run([sys.executable, '-c', pip_bootstrap, 'install', '--proxy=',
                    '-r', str(requirements_file)], cwd=str(ROOT), check=True)
    importlib.invalidate_caches()
    remaining = _missing_requirements(requirements_file)
    if remaining:
        raise RuntimeError('Requirements still unavailable after installation: ' + ', '.join(remaining))
    print('  Requirements installed. Starting MIDxCYBERZONE...', flush=True)


# Install before any runtime network clients are constructed. Child workers
# install the same hooks separately in their own Python processes.
if __name__ == '__main__':
    from google_dns import install as _install_google_dns
    _install_google_dns()
    try:
        ensure_requirements()
        _install_google_dns()  # configure aiohttp if it was just installed
    except (OSError, ValueError, RuntimeError, subprocess.CalledProcessError) as exc:
        print(f'  Could not install/check requirements: {exc}', file=sys.stderr)
        print('  Install pip and check your internet connection, then retry.', file=sys.stderr)
        sys.exit(1)

from shared_accounts import load_accounts
import nggl_core as nggl
from rank_config import MATCH_MODE, MODE_LABEL, WORKER_FILE, require_mode
from br_lifecycle import next_br_requeue_delay
from br_match_deadline import BR_MATCH_FALLBACK_EXIT_CODE


BANNER_DEVELOPERS = ("@def_rusherexe", "@LONECODEX_OFFICIAL", "@Mid2n")
_BANNER_GLYPHS = {
    'M': ('*   *', '** **', '* * *', '*   *', '*   *'),
    'I': ('*****', '  *  ', '  *  ', '  *  ', '*****'),
    'D': ('**** ', '*   *', '*   *', '*   *', '**** '),
    'x': ('*   *', ' * * ', '  *  ', ' * * ', '*   *'),
    'C': (' ****', '*    ', '*    ', '*    ', ' ****'),
    'Y': ('*   *', ' * * ', '  *  ', '  *  ', '  *  '),
    'B': ('**** ', '*   *', '**** ', '*   *', '**** '),
    'E': ('*****', '*    ', '**** ', '*    ', '*****'),
    'R': ('**** ', '*   *', '**** ', '*  * ', '*   *'),
    'Z': ('*****', '   * ', '  *  ', ' *   ', '*****'),
    'O': (' *** ', '*   *', '*   *', '*   *', ' *** '),
    'N': ('*   *', '**  *', '* * *', '*  **', '*   *'),
}


def banner():
    """Readable, width-aware banner; ANSI color is used only on a terminal."""
    columns = shutil.get_terminal_size(fallback=(80, 24)).columns
    width = max(20, min(80, columns))
    inner = width - 4
    color = sys.stdout.isatty() and not os.environ.get("NO_COLOR") and os.environ.get("TERM") != "dumb"
    def paint(text, code):
        return f"\033[{code}m{text}\033[0m" if color else text
    def line(text="", code="37", centered=False):
        for part in textwrap.wrap(text, inner, break_long_words=True, break_on_hyphens=False) or [""]:
            content = part.center(inner) if centered else part.ljust(inner)
            print(paint("│ ", "36") + paint(content, code) + paint(" │", "36"))
    print()
    print(paint('-' * width, '97'))
    print(paint('-' * width, '97'))
    # The star title sits above the box, with a distinct five-column M.
    letters_per_line = max(1, (width + 1) // 6)
    title = 'MIDxCYBERZONE'
    sections = [title] if len(title) <= letters_per_line else ['MIDx', 'CYBERZONE']
    chunks = [word[i:i + letters_per_line] for word in sections
              for i in range(0, len(word), letters_per_line)]
    for index, word in enumerate(chunks):
        for row in range(5):
            art = ' '.join(_BANNER_GLYPHS[letter][row] for letter in word)
            print(paint(art.center(width), '1;97'))
        if index + 1 < len(chunks):
            print()
    print(paint("╭" + "─" * (width - 2) + "╮", "36"))
    line(MODE_LABEL + " SQUAD CONTROL PANEL", "1;97", True)
    line()
    line("This is a free src made by MIDxCYBERZONE team,", "1;93", True)
    line("contact admin if you see someone selling this.", "1;93", True)
    line()
    line("Developers: " + ", ".join(BANNER_DEVELOPERS), "90", True)
    print(paint("├" + "─" * (width - 2) + "┤", "36"))
    for item in ("1  Generate guest accounts", "2  Join guild manually",
                 "3  Start " + MODE_LABEL + " matches", "4  Show saved accounts", "0  Exit"):
        line(item, "97")
    print(paint("╰" + "─" * (width - 2) + "╯", "36"))


def select_accounts():
    accounts=load_accounts(str(ROOT/'accs.txt'))
    if not accounts:
        print('  No accounts found in accs.txt. Generate accounts first.')
        return []
    for i,acc in enumerate(accounts,1):
        print(f"  {i}. {acc.get('name') or 'Guest'} | UID {acc.get('uid')} | {acc.get('region') or 'IND'}")
    raw=input('  Account numbers, comma-separated (or all): ').strip().lower()
    if raw=='all': return accounts
    try:
        indices=[int(x.strip()) for x in raw.split(',')]
        if not indices or len(indices)!=len(set(indices)) or any(i<1 or i>len(accounts) for i in indices):
            raise ValueError
        return [accounts[i-1] for i in indices]
    except ValueError:
        print('  Invalid account selection.')
        return []


DEVICE_ROTATION_FILE = ROOT / 'device_rotation.json'


def _rotation_key(rec):
    identity = str(rec.get('uid') or rec.get('access_token') or '')
    if not identity:
        raise ValueError('Account has no stable identity for device rotation')
    return hashlib.sha256(identity.encode()).hexdigest()


def _load_rotation():
    if not DEVICE_ROTATION_FILE.exists(): return {}
    data = json.loads(DEVICE_ROTATION_FILE.read_text(encoding='utf-8'))
    if not isinstance(data, dict): raise ValueError('Invalid device rotation file')
    return data


def _save_rotation(data):
    tmp = DEVICE_ROTATION_FILE.with_suffix('.tmp')
    tmp.write_text(json.dumps(data, indent=2), encoding='utf-8')
    os.replace(tmp, DEVICE_ROTATION_FILE)


def match_device(rec):
    """Keep a device ID and one selected reported profile stable per account."""
    state = _load_rotation(); key = _rotation_key(rec)
    entry = state.get(key)
    changed = False
    if not entry or not entry.get('device_id'):
        entry = {'device_id': 'Google|' + str(uuid.uuid4())}
        state[key] = entry
        changed = True
    if not entry.get('profile_id'):
        entry['profile_id'] = random.choice(tuple(PROFILES))
        changed = True
    if not entry.get('reported_ip'):
        entry['reported_ip'] = DEFAULT_REPORTED_IP
        changed = True
    if entry['profile_id'] not in PROFILES:
        raise ValueError('Unknown stored device profile; restore device_rotation.json or check profiles')
    if changed: _save_rotation(state)
    return entry['device_id']


def match_profile(rec):
    state = _load_rotation()
    return PROFILES[state[_rotation_key(rec)]['profile_id']]


def match_reported_ip(rec):
    return _load_rotation()[_rotation_key(rec)]['reported_ip']


class LoginFailure(RuntimeError):
    pass


async def login(rec, device_id=None, device_profile=None, reported_ip=None, force_fresh=False):
    region=(rec.get('region') or 'IND').upper()
    if rec.get('uid') and (rec.get('pass') or rec.get('password')):
        if device_id is None and device_profile is None and reported_ip is None and not force_fresh:
            ad=await nggl.process_account_uid_pass(str(rec['uid']),rec.get('pass') or rec.get('password'),region)
        else:
            ad=await nggl.process_account_uid_pass(str(rec['uid']),rec.get('pass') or rec.get('password'),region,device_id=device_id,device_profile=device_profile,reported_ip=reported_ip,force_fresh=force_fresh)
    elif rec.get('access_token'):
        if device_id is None and device_profile is None and reported_ip is None and not force_fresh:
            ad=await nggl.process_account_token(rec['access_token'],region)
        else:
            ad=await nggl.process_account_token(rec['access_token'],region,device_id=device_id,device_profile=device_profile,reported_ip=reported_ip,force_fresh=force_fresh)
    else:
        raise ValueError('Account needs guest UID and password or access token')
    if not ad:
        raise LoginFailure('NGGL login failed; check the stage and HTTP status above')
    return ad




def bridge_data(ad):
    def keyhex(name):
        k=ad.get(name)
        if isinstance(k,(bytes,bytearray)): return bytes(k).hex()
        if isinstance(k,str): return k
        raise ValueError(f'NGGL login did not return {name}')
    data = {'uid':str(ad.get('uid','')), 'account_id':ad['account_id'],
            'open_id':ad.get('open_id',''), 'access_token':ad.get('access_token',''),
            'token':ad['token'], 'server_time':ad['server_time'],
            'aes_key_hex':keyhex('aes_ak'), 'aes_iv_hex':keyhex('iv_i'),
            'functional_addrs':ad['functional_addrs'],
            'informational_addrs':ad.get('informational_addrs',''),
            'region':ad.get('region','IND'), 'nickname':ad.get('nickname','?'),
            'clan_id':ad.get('clan_id',0), 'clan_compiled_data':ad.get('clan_compiled_data',''),
            'client_version':ad.get('client_version',''),
            'release_version':ad.get('release_version',''), 'server_url':ad.get('server_url','')}
    # Optional per-login inputs for the supplied compact BR-ranked format.
    # No capture values, guessed clocks, or account-file fallbacks are inserted.
    if ad.get('br_rank_loading') is not None:
        data['br_rank_loading'] = ad['br_rank_loading']
    return data


async def join_guild():
    selected=select_accounts()
    if not selected: return
    guild=input('  Guild ID: ').strip()
    if not guild.isdigit():
        print('  Invalid guild ID.')
        return
    print('  Sending manual join requests; a successful HTTP response is not proof of membership.')
    for rec in selected:
        try:
            ad=await login(rec)
            ok=await nggl.join_clan(ad['token'],guild)
            print(f"  {rec.get('name') or rec['uid']}: {'request accepted' if ok else 'not confirmed'}")
        except Exception as exc:
            print(f"  {rec.get('name') or rec['uid']}: {type(exc).__name__}")


async def _await_cleanup_safely(coro):
    """Finish local cleanup before propagating repeated cancellation."""
    task = _create_task(coro)
    interrupted = False
    while not task.done():
        try:
            await _shield(task)
        except asyncio.CancelledError:
            interrupted = True
    result = task.result()
    if interrupted:
        raise asyncio.CancelledError
    return result


async def _relay_worker_output(reader, squad_no):
    """Label concurrent worker lines without buffering an unbounded line."""
    pending = b''
    while True:
        chunk = await reader.read(4096)
        if not chunk:
            break
        pending += chunk
        while b'\n' in pending:
            line, pending = pending.split(b'\n', 1)
            print(f'  [Squad {squad_no}] ' + line.decode('utf-8', errors='replace').rstrip('\r'), flush=True)
        if len(pending) >= 8192:
            print(f'  [Squad {squad_no}] ' + pending.decode('utf-8', errors='replace'), flush=True)
            pending = b''
    if pending:
        print(f'  [Squad {squad_no}] ' + pending.decode('utf-8', errors='replace').rstrip('\r'), flush=True)


async def _stop_worker(proc, relay, isolated_session):
    """Ask the worker to clean up on Ctrl+C; bound an unresponsive shutdown."""
    # A cancellation can occur while the credentials pipe is being written or
    # before a freshly spawned worker is handed back to the caller.
    try:
        if proc.stdin is not None:
            proc.stdin.close()
    except (OSError, RuntimeError):
        pass
    if proc.returncode is None:
        try:
            if isolated_session:
                proc.send_signal(signal.SIGINT)
            else:
                proc.terminate()
        except ProcessLookupError:
            pass
        try:
            await asyncio.wait_for(proc.wait(), 8)
        except asyncio.TimeoutError:
            if proc.returncode is None:
                try:
                    proc.terminate()
                except ProcessLookupError:
                    pass
            try:
                await asyncio.wait_for(proc.wait(), 3)
            except asyncio.TimeoutError:
                if proc.returncode is None:
                    try:
                        proc.kill()
                    except ProcessLookupError:
                        pass
                await proc.wait()
    if relay is not None:
        try:
            await asyncio.wait_for(_gather(relay, return_exceptions=True), 2)
        except asyncio.TimeoutError:
            relay.cancel()
            await _gather(relay, return_exceptions=True)


async def launch_worker(data, match_mode=MATCH_MODE, *, squad_no=None):
    match_mode = require_mode(match_mode)
    if squad_no is not None and (type(squad_no) is not int or not 1 <= squad_no <= 1000000):
        raise ValueError('Invalid squad number')
    payload = {'accounts': data, 'match_mode': match_mode}
    spawn = {'cwd': str(ROOT), 'stdin': asyncio.subprocess.PIPE}
    if squad_no is not None:
        payload['squad_no'] = squad_no
        spawn.update(stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
    isolated_session = os.name == 'posix'
    if isolated_session:
        # Ctrl+C reaches the frontend; it forwards one SIGINT to each worker
        # and waits for worker cleanup instead of immediately killing them.
        spawn['start_new_session'] = True
    # Shield process creation: otherwise a cancellation can lose the handle
    # after the OS started the child, leaving an untracked match worker alive.
    spawn_task = _create_task(asyncio.create_subprocess_exec(
        sys.executable, '-u', str(ROOT / WORKER_FILE), **spawn))
    try:
        proc = await _shield(spawn_task)
    except BaseException:
        async def stop_if_spawned():
            try:
                child = await spawn_task
            except BaseException:
                return
            output = _create_task(_relay_worker_output(child.stdout, squad_no)) if squad_no is not None else None
            await _stop_worker(child, output, isolated_session)
        await _await_cleanup_safely(stop_if_spawned())
        raise
    relay = None
    try:
        if squad_no is not None:
            relay = _create_task(_relay_worker_output(proc.stdout, squad_no))
        proc.stdin.write((json.dumps(payload) + '\n').encode())
        await proc.stdin.drain()
        proc.stdin.close()
        await proc.stdin.wait_closed()
        code = await proc.wait()
        if relay is not None:
            await relay
        return code
    except BaseException:
        await _await_cleanup_safely(_stop_worker(proc, relay, isolated_session))
        raise


REQUEUE_MIN_DELAY = 1.0
REQUEUE_MAX_DELAY = 15.0
FAILED_RETRY_DELAY = 5.0

def next_requeue_delay(rng=random, match_mode=MATCH_MODE):
    require_mode(match_mode)
    return next_br_requeue_delay(rng)


def split_squads(accounts):
    """Keep file order: rows 1–4, 5–8, etc.; never reshuffle failed IDs."""
    return [accounts[i:i + 4] for i in range(0, len(accounts), 4)]


def _record_identity_keys(record):
    """Conservative local duplicate checks; never print these identity values."""
    keys = set()
    for field in ('uid', 'open_id', 'ingame_id'):
        value = str(record.get(field) or '').strip()
        if value and value != '0':
            if field in ('uid', 'ingame_id') and value.isascii() and value.isdigit():
                value = value.lstrip('0') or '0'
            keys.add((field, value))
    token = record.get('access_token')
    if isinstance(token, str) and token:
        keys.add(('access_token_sha256', hashlib.sha256(token.encode('utf-8')).digest()))
    return keys


def _plan_parallel_squads(accounts):
    """Validate each fixed group independently; do not silently reshuffle it."""
    plans, claimed = [], set()
    for number, squad in enumerate(split_squads(accounts), 1):
        if len(squad) < 2:
            print(f'  [Squad {number}] Only one saved account remains; skipping this squad (minimum is two).')
            continue
        if any(not isinstance(rec, dict) for rec in squad):
            print(f'  [Squad {number}] Invalid account record in this fixed group; skipping this squad.')
            continue
        regions = {str(rec.get('region') or 'IND').strip().upper() for rec in squad}
        if len(regions) != 1 or not next(iter(regions)):
            print(f'  [Squad {number}] Saved account regions differ or are missing; skipping this squad.')
            continue
        local = set()
        duplicate = False
        for rec in squad:
            keys = _record_identity_keys(rec)
            if keys & (local | claimed):
                duplicate = True
            local.update(keys)
        if duplicate:
            print(f'  [Squad {number}] Duplicate account identity detected; skipping this squad to avoid concurrent reuse.')
            continue
        claimed.update(local)
        plans.append((number, squad))
    return plans


class _SquadReservations:
    """Reserve resolved game IDs across live squads; event-loop owned, no awaits."""
    def __init__(self):
        self.owners = {}

    def claim(self, squad_no, rows):
        ids = []
        for row in rows:
            raw = row.get('account_id')
            if isinstance(raw, bool) or not isinstance(raw, (int, str)):
                return False
            text = str(raw)
            if not text.isascii() or not text.isdigit() or len(text) > 20:
                return False
            value = int(text)
            if not 0 < value < (1 << 64):
                return False
            ids.append(value)
        if len(ids) != len(set(ids)):
            return False
        if any(uid in self.owners and self.owners[uid] != squad_no for uid in ids):
            return False
        for uid in ids:
            self.owners[uid] = squad_no
        return True

    def release(self, squad_no):
        for uid, owner in tuple(self.owners.items()):
            if owner == squad_no:
                del self.owners[uid]


async def _run_parallel_squad(number, squad, rounds, match_mode, reservations):
    """Independent match/cleanup/retry loop for one fixed group of accounts."""
    label = f'[Squad {number}]'
    try:
        for round_no in range(1, rounds + 1):
            refreshed_after_cache_failure = False
            force_fresh_next = False
            attempt_no = 0
            while True:
                attempt_no += 1
                print(f'\n  {label} === Round {round_no}/{rounds}, match attempt {attempt_no} ({len(squad)} accounts) ===')
                used_cache = False
                force_this_attempt = force_fresh_next
                force_fresh_next = False
                authenticated = []
                # Each squad checks its leader first; other squads run at the
                # same time and are never aborted by this squad's login error.
                for member_no, rec in enumerate(squad, 1):
                    print(f'  {label} [LOGIN] Member {member_no}/{len(squad)}: ' +
                          ('refreshing session...' if force_this_attempt else 'checking session cache...'))
                    try:
                        ad = await login(rec, force_fresh=True) if force_this_attempt else await login(rec)
                        used_cache = used_cache or bool(ad.get('_cache_hit'))
                        authenticated.append(bridge_data(ad))
                    except asyncio.CancelledError:
                        raise
                    except Exception as exc:
                        # Do not print the exception text: it can contain tokens.
                        print(f'  {label} Login failed for member {member_no} ({type(exc).__name__}); '
                              'skipping this squad. A login error does not by itself prove a ban.')
                        return 'skipped'
                confirmed_regions = {str(a.get('region') or '').strip().upper() for a in authenticated}
                if len(confirmed_regions) != 1 or not next(iter(confirmed_regions)):
                    print(f'  {label} Logged-in account regions differ or are missing; skipping this squad.')
                    return 'skipped'
                if not reservations.claim(number, authenticated):
                    print(f'  {label} Duplicate or invalid in-game account identity; skipping this squad.')
                    return 'skipped'
                try:
                    code = await launch_worker(authenticated, match_mode=match_mode, squad_no=number)
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    print(f'  {label} Worker attempt failed ({type(exc).__name__}).')
                    code = 1
                if code == 0:
                    break
                if code == BR_MATCH_FALLBACK_EXIT_CODE:
                    print(f'  {label} BR fallback: requeueing this same squad now; server end was not confirmed.')
                    continue
                if code == 130:
                    print(f'  {label} Worker stopped; this squad will not retry.')
                    return 'skipped'
                if used_cache and not refreshed_after_cache_failure:
                    force_fresh_next = True
                    refreshed_after_cache_failure = True
                    print(f'  {label} Cached session may have been rejected; retrying once with fresh login.')
                print(f'  {label} Match attempt did not complete; retrying the same squad in 5 seconds. '
                      'Server match end may be unconfirmed.')
                await asyncio.sleep(FAILED_RETRY_DELAY)
            if round_no < rounds:
                delay = next_requeue_delay(match_mode=match_mode)
                print(f'  {label} Next round begins after {delay:.1f} seconds and local cleanup.')
                await asyncio.sleep(delay)
        print(f'  {label} Requested rounds finished.')
        return 'completed'
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        print(f'  {label} Unexpected error ({type(exc).__name__}); stopping only this squad.')
        return 'skipped'
    finally:
        reservations.release(number)


async def start_matches(match_mode=MATCH_MODE):
    match_mode = require_mode(match_mode)
    # Keep invalid and duplicate nonblank rows in their original positions;
    # dropping them here would silently regroup the surrounding accounts.
    accounts = load_accounts(str(ROOT / 'accs.txt'), preserve_slots=True)
    plans = _plan_parallel_squads(accounts)
    if not plans:
        print('  No eligible squads: each fixed group needs at least two unique accounts in the same region.')
        return
    try:
        rounds = int(input('  Matches per squad (1–10000): ').strip())
        if not 1 <= rounds <= 10000:
            raise ValueError
    except ValueError:
        print('  Invalid match count.')
        return
    print(f'  Selected {MODE_LABEL} squad match mode.')
    print('  Requesting game mode 1 / ranked match type 2; classic assignments will not be joined.')
    print(f'  Starting {len(plans)} independent squad(s) in parallel, using {sum(len(s) for _, s in plans)} saved accounts.')
    print('  Groups follow accs.txt order; each squad checks its first member first. Stop all with Ctrl+C.')
    print('  A failed account login skips only its own squad; a login failure does not prove a ban.')
    print('  Matched self death stops movement; all controlled members must be inactive before local cleanup.')
    print('  BR movement only: no active-skill casts or automatic firing; saved loadout left unchanged.')
    print('  Each squad gets a fresh 11 minutes 30 seconds after all its match assignments; an active match may be interrupted.')
    reservations = _SquadReservations()
    tasks = [_create_task(_run_parallel_squad(number, squad, rounds, match_mode, reservations))
             for number, squad in plans]
    try:
        outcomes = await _gather(*tasks)
    except BaseException:
        for task in tasks:
            if not task.done() and not task.cancelling():
                task.cancel()
        async def drain():
            await _gather(*tasks, return_exceptions=True)
        await _await_cleanup_safely(drain())
        raise
    completed = sum(outcome == 'completed' for outcome in outcomes)
    print(f'  Parallel BR run finished: {completed} squad(s) completed requested rounds; '
          f'{len(plans) - completed} squad(s) skipped or stopped.')


async def main():
    try:
        while True:
            banner()
            try: choice=input('  Select: ').strip()
            except EOFError: break
            if choice=='0': break
            if choice=='1':
                subprocess.run([sys.executable,str(ROOT/'generate_accounts.py')],cwd=str(ROOT),check=False)
            elif choice=='2': await join_guild()
            elif choice=='3':
                await start_matches()
            elif choice=='4':
                accounts=load_accounts(str(ROOT/'accs.txt'))
                if not accounts: print('  No saved accounts.')
                for i,a in enumerate(accounts,1): print(f"  {i}. {a.get('name') or 'Guest'} | UID {a.get('uid')} | {a.get('region') or 'IND'}")
            else: print('  Invalid option.')
    finally:
        try: await nggl.client.aclose()
        except Exception: pass

if __name__=='__main__':
    try: asyncio.run(main())
    except KeyboardInterrupt: print('\n  Stopped.')
