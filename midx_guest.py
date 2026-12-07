"""MIDx-source guest-registration adapter for the existing account menu.

The supplied program is untrusted: it is not imported or executed. This small
adapter reproduces its registration/MajorRegister/NewbieChoice flow and, by the
user's explicit choice, its external activator call. The token step uses the
pre-hybrid account generator's existing guest_token routine instead. The
activator gets the freshly-created UID and password in a GET query and can
therefore retain or use those credentials. Never use this with an account whose
credentials you are unwilling to share. New generator calls verify TLS and refuse
redirects; the old token routine is retained with those same safeguards.

No Tor rotation, auto-installer, remote configuration executable, original
banner, saved third-party code or old guest credentials are used. Static source
protocol values may become stale and have not been verified against a live game.
"""
from datetime import timezone
from email.utils import parsedate_to_datetime
import hashlib
import hmac
import json
import math
import os
from pathlib import Path
import secrets
import stat
import string
import tempfile
import threading
import time
import uuid

import requests
from shared_accounts import _FIELDS, _LOCK, _clean, load_accounts

# These locks coordinate the three generator threads in this process.
# The account store has its own lock for normal append/update operations.
_OUTPUT_LOCK = threading.RLock()
_RECOVERY_LOCK = threading.Lock()
_UID_LOCK = threading.Lock()
_IN_FLIGHT_UIDS = set()


def _log_lines(*lines):
    """Keep each worker's progress or recovery message together."""
    with _OUTPUT_LOCK:
        for line in lines:
            print(line, flush=True)


SOURCE_SHA256 = '9f71227327b02b2eb071300c6a23aed922a0a804c5fc8ce526c83d02cb40bd44'
REGISTER_URL = 'https://100067.connect.garena.com/api/v2/oauth/guest:register'
GAME_BASE = 'https://loginbp.ppmainecoonghj.com/'
MAJOR_REGISTER_URL = GAME_BASE + 'MajorRegister'
NEWBIE_CHOICE_URL = GAME_BASE + 'ChooseNewbieChoice'
MAJOR_LOGIN_URL = GAME_BASE + 'MajorLogin'
GET_LOGIN_URLS = frozenset((
    'https://client.ind.freefiremobile.com/GetLoginData',
    'https://client.us.freefiremobile.com/GetLoginData',
    'https://clientbp.ggpolarbear.com/GetLoginData',
))
ACTIVATOR_URL = 'https://divan-activator.vercel.app/bind'
SOURCE_APP_ID = 100067
SOURCE_REGISTER_VERSION = '2.133.21'
SOURCE_RELEASE = 'OB55'
SOURCE_LANGUAGE = 'en'
MSDK_USER_AGENT = 'GarenaMSDK/4.0.42(KB2003 ;Android 13;en;HK;app 2.130.1 2019118332;)'
UNITY_USER_AGENT = 'UnityPlayer/2018.4.12f1 (UnityWebRequest/1.0, libcurl/8.5.0-DEV)'
SOURCE_REGIONS = frozenset(('ME', 'IND', 'ID', 'VN', 'TH', 'BD', 'PK', 'TW', 'CIS', 'SAC', 'BR'))
_XOR_KEY = bytes((0x30,0x30,0x30,0x32,0x30,0x31,0x37,0x30,
                  0x30,0x30,0x30,0x30,0x32,0x30,0x31,0x37,
                  0x30,0x30,0x30,0x30,0x30,0x32,0x30,0x31,
                  0x37,0x30,0x30,0x30,0x30,0x30,0x32,0x30))
# Statically extracted opaque protocol value from the supplied source, not a
# runtime key or a captured session. Its semantics and server acceptance are
# unverified. No downloaded code is executed to populate it.
_SOURCE_FIELD_22_HEX = (
    '474752450101010062020000a78910bd098e3ff2e4345d59a31db114ea088f37e32e65212ff96621793d9eb78720d0bf2ac9'
    '5176569765247ada5eb01376b3b9931794a4946d76ef8890779f3f2129317e6e1cb2fdcf7b06247cea343b8d4f167eff85a2'
    'e1dfe99b4583a7e1a155dbe7f7f85cff3b223eb77222ec1228f3ee1ef6ce7f8ca24b00a554e497328812f8df74c82d519ae3'
    'e3ceab436eb145e8a517089a7cef6a4efb22214b2a4b19989b74807584afe5e52825e7ac60e19a596a9bf02d961de6a0ed25'
    '15ec6023fdb7684d9464b97b21c527ce61b6bee4ef30d20a1fa33a996952d44d44e44f2f86c768aaf2a7808ad60f91048dca'
    '0207961ba7c2555c48341b30190debc775edb2cee244cf51fca3760ce4388be2db45e80b813b5beb9c784007b7762d7a1e42'
    '8affc8a3a4cd76cbaef648a274297fde33233dccd3f272cb77f39a1affe0365a24954111f768f720e77535af024bea2b2726'
    'c3bac992374755c3deacf09235e6865d456e651680d115a751a797225eaacdf9a513cf104526e1a32e5296e111a33ae581a6'
    '3850837921df8489adfd41ea895b7cf3f5b2e45d538a6e4f032f590ccbb7daf5fa9c50adadee07996614c3f957bda349e6c4'
    '84fdf55970d1943ad7955a76671298b6d98b636b69ebde6bc94dbd93ac3393a6ae230130445b2d744189167854a5617be239'
    '3e7d8fbb5719a1b47541ba466167e3e05a6c244f1301ee2035acf94dffc8adbde747d5cd85e35ead3acc372a59c4220e54bf'
    '63f9d80485f3de2518495c1d0f78c911d2da595911fd2a1989cf17cf3ded5f6c92dea64d675c555c11df92d6c517ca5d0d61'
    'a8962f43f76ec7e87596c8325ebf9ab0f8e6d2eca33c511ceac6980906ebd68c478665591dcecf788ec6ef34cfbe3fcc279c'
    '6147c5bf91cd43cdc9704236'
)
SOURCE_FIELD_22 = bytes.fromhex(_SOURCE_FIELD_22_HEX)
_ALLOWED = frozenset({('POST', REGISTER_URL),
                      ('POST', MAJOR_REGISTER_URL), ('POST', NEWBIE_CHOICE_URL),
                      ('POST', MAJOR_LOGIN_URL), ('GET', ACTIVATOR_URL)}) | frozenset(
                          ('POST', url) for url in GET_LOGIN_URLS)


class GuestStageError(RuntimeError):
    """A redacted error: never include a request URL, response body or secret."""
    def __init__(self, stage, detail, *, http_status=None, retry_after=None):
        self.stage, self.detail = stage, detail
        self.http_status, self.retry_after = http_status, retry_after
        super().__init__(f'{stage}: {detail}')


def _retry_after_seconds(response):
    """Return a nonnegative Retry-After delay without logging the response."""
    try:
        headers = getattr(response, 'headers', None)
        if headers is None:
            return None
        value = headers.get('Retry-After')
        if value is None:
            value = next((v for k, v in headers.items() if str(k).lower() == 'retry-after'), None)
        if not isinstance(value, str):
            return None
        value = value.strip()
        if not value or len(value) > 100:
            return None
        if value.isascii() and value.isdigit():
            return int(value) if len(value) <= 10 else 2**31 - 1
        date = parsedate_to_datetime(value)
        if date.tzinfo is None:
            date = date.replace(tzinfo=timezone.utc)
        return max(0, math.ceil(date.timestamp() - time.time()))
    except (AttributeError, TypeError, ValueError, OverflowError, IndexError):
        return None


def _request(session, method, url, stage, timeout, **kwargs):
    if (method, url) not in _ALLOWED:
        raise GuestStageError(stage, 'destination not allowed')
    try:
        response = session.request(method, url, timeout=timeout, verify=True,
                                   allow_redirects=False, **kwargs)
    except requests.exceptions.Timeout:
        raise GuestStageError(stage, 'timeout; outcome may be unknown') from None
    except requests.exceptions.RequestException:
        raise GuestStageError(stage, 'network or TLS error') from None
    except Exception:
        raise GuestStageError(stage, 'request failed') from None
    status = getattr(response, 'status_code', None)
    if type(status) is not int or status != 200:
        detail = f'HTTP {status}' if type(status) is int and 100 <= status <= 599 else 'invalid HTTP response'
        raise GuestStageError(stage, detail,
                              http_status=status if type(status) is int and 100 <= status <= 599 else None,
                              retry_after=_retry_after_seconds(response) if status == 429 else None)
    return response


class AttemptCancelled(Exception):
    """A worker was stopped before it sent a guest-registration request."""


class GenerationPacer:
    """Coordinate one batch without replaying ambiguous registration requests.

    Three workers can overlap token, activation and login work. Guest creation
    is serialized and spaced; MajorRegister calls are separately spaced. A 429
    delays future guest requests but never replays the request that received it.
    """
    def __init__(self, *, register_gap=4.0, major_gap=1.0, unconfirmed_gap=4.0,
                 rate_limit_base=30.0, max_auto_wait=120.0):
        self.register_gap = max(0.0, float(register_gap))
        self.major_gap = max(0.0, float(major_gap))
        self.unconfirmed_gap = max(0.0, float(unconfirmed_gap))
        self.rate_limit_base = max(0.0, float(rate_limit_base))
        self.max_auto_wait = max(0.0, float(max_auto_wait))
        self._register_lock = threading.Lock()
        self._major_lock = threading.Lock()
        self._stop = threading.Event()
        self._register_not_before = 0.0
        self._major_not_before = 0.0
        self._registration_rate_limits = 0
        self._major_rate_limits = 0
        self._unconfirmed_major = 0
        self._major_blocked = False
        # Accessed only under _UID_LOCK; prevents reuse within this batch even
        # when an earlier guest failed verification and was not saved.
        self._seen_uids = set()

    @property
    def stopped(self):
        return self._stop.is_set()

    def stop_pending(self):
        """Wake workers that have not yet started guest registration."""
        self._stop.set()

    def register(self, request):
        # This lock covers the request as well as the start-time gate: never
        # send two guest-registration requests at the same time in this batch.
        with self._register_lock:
            if self.stopped:
                raise AttemptCancelled()
            while True:
                delay = self._register_not_before - time.monotonic()
                if delay <= 0:
                    break
                if self._stop.wait(delay):
                    raise AttemptCancelled()
            if self.stopped:
                raise AttemptCancelled()
            self._register_not_before = time.monotonic() + self.register_gap
            try:
                uid = request()
            except GuestStageError as exc:
                if exc.http_status == 429:
                    self._registration_rate_limits += 1
                    exponential = self.rate_limit_base * (2 ** min(self._registration_rate_limits - 1, 4))
                    delay = max(exponential, float(exc.retry_after or 0))
                    if delay > self.max_auto_wait:
                        self.stop_pending()
                        _log_lines('  Register HTTP 429: cooldown exceeds the automatic wait limit; stopping new registrations.')
                    else:
                        self._register_not_before = max(self._register_not_before, time.monotonic() + delay)
                        _log_lines(f'  Register HTTP 429: pausing new registrations for at least {math.ceil(delay)} seconds; the failed attempt will not be retried.')
                raise
            self._registration_rate_limits = 0
            return uid

    def major_register(self, request):
        # Accounts already registered are normally allowed to finish even if
        # the user interrupts; only work before guest registration is cancelled.
        with self._major_lock:
            if self._major_blocked:
                raise GuestStageError('MajorRegister', 'cooldown too long; request not sent')
            delay = self._major_not_before - time.monotonic()
            if delay > 0:
                time.sleep(delay)
            self._major_not_before = time.monotonic() + self.major_gap
            try:
                account_id = request()
            except GuestStageError as exc:
                self._unconfirmed_major += 1
                delay = self.unconfirmed_gap
                if exc.http_status == 429:
                    self.stop_pending()
                    self._major_rate_limits += 1
                    exponential = self.rate_limit_base * (2 ** min(self._major_rate_limits - 1, 4))
                    delay = max(delay, exponential, float(exc.retry_after or 0))
                    if delay > self.max_auto_wait:
                        # Do not send queued requests earlier than requested;
                        # their guests remain unsaved rather than waiting forever.
                        self._major_blocked = True
                        _log_lines('  MajorRegister HTTP 429: cooldown exceeds the automatic wait limit; stopping registrations and skipping queued MajorRegister calls.')
                    else:
                        _log_lines(f'  MajorRegister HTTP 429: stopping new registrations; waiting at least {math.ceil(delay)} seconds before other MajorRegister calls.')
                elif self._unconfirmed_major >= 2:
                    self.stop_pending()
                    _log_lines('  MajorRegister was not confirmed twice; stopping new registrations to avoid more incomplete guests.')
                if not self._major_blocked:
                    self._major_not_before = max(self._major_not_before, time.monotonic() + delay)
                raise
            self._unconfirmed_major = 0
            self._major_rate_limits = 0
            return account_id


def _json(response, stage):
    try:
        value = response.json()
    except Exception:
        raise GuestStageError(stage, 'invalid JSON response') from None
    if not isinstance(value, dict):
        raise GuestStageError(stage, 'invalid JSON response')
    return value


def _credential(value, name, max_length=32768):
    if not isinstance(value, str) or not 0 < len(value) <= max_length:
        raise GuestStageError(name, 'missing or invalid response field')
    if any(ord(c) < 32 or ord(c) == 127 for c in value) or '|' in value:
        raise GuestStageError(name, 'missing or invalid response field')
    return value


def _uid(value, stage):
    if type(value) not in (str, int):
        raise GuestStageError(stage, 'missing or invalid UID')
    value = str(value)
    if not value.isascii() or not value.isdigit() or len(value) > 24 or int(value) <= 0:
        raise GuestStageError(stage, 'missing or invalid UID')
    return value


def new_password():
    # No password prefix is asked for because the existing UI does not have one.
    # Keep passwords unpredictable instead of reusing an encoded fixed suffix.
    return ''.join(secrets.choice(string.ascii_uppercase + string.digits) for _ in range(64))


def new_name(prefix):
    prefix = str(prefix or 'vai')[:7]
    digits = f'{secrets.randbelow(99999) + 1:05d}'
    return prefix + digits.translate(str.maketrans('0123456789', '⁰¹²³⁴⁵⁶⁷⁸⁹'))


def register_guest(session, password, secret):
    payload = {'app_id': SOURCE_APP_ID, 'client_type': 2, 'password': password, 'source': 2}
    body = json.dumps(payload, separators=(',', ':'))
    signature = hmac.new(secret.encode('utf-8'), body.encode('utf-8'), hashlib.sha256).hexdigest()
    headers = {'User-Agent': MSDK_USER_AGENT, 'Accept': 'application/json',
               'Content-Type': 'application/json; charset=utf-8', 'Connection': 'Keep-Alive',
               'Accept-Encoding': 'gzip', 'Authorization': f'Signature {signature}'}
    result = _json(_request(session, 'POST', REGISTER_URL, 'Register', 15,
                            data=body, headers=headers), 'Register')
    if type(result.get('code')) is not int or result.get('code') != 0 or not isinstance(result.get('data'), dict):
        raise GuestStageError('Register', 'registration was not confirmed')
    return _uid(result['data'].get('uid'), 'Register')


def request_token(engine, tag, uid, password):
    """Use the earlier account generator's token routine for this new guest."""
    device_id = '02-' + str(uuid.uuid4())
    try:
        result = engine.guest_token(tag, uid, device_id, password)
    except Exception:
        # The legacy function can embed response data in exception text.
        raise GuestStageError('Token', 'previous generator token grant failed') from None
    if not isinstance(result, dict):
        raise GuestStageError('Token', 'missing or invalid response field')
    access = _credential(result.get('access_token'), 'Token')
    open_id = _credential(result.get('open_id'), 'Token', max_length=1024)
    try:
        platform = int(result.get('platform', result.get('main_active_platform', 4)) or 4)
        if not 0 <= platform <= 255:
            raise ValueError('platform out of range')
    except (TypeError, ValueError, OverflowError):
        raise GuestStageError('Token', 'invalid platform') from None
    return access, open_id, platform


def _varint(value):
    if type(value) is not int or not 0 <= value <= 0xffffffffffffffff:
        raise ValueError('invalid unsigned integer')
    out = bytearray()
    while value >= 128:
        out.append((value & 127) | 128)
        value >>= 7
    out.append(value)
    return bytes(out)


def _field_int(number, value):
    return _varint(number << 3) + _varint(value)


def _field_bytes(number, value):
    if isinstance(value, str):
        value = value.encode('utf-8')
    if not isinstance(value, bytes):
        raise ValueError('invalid length-delimited field')
    return _varint((number << 3) | 2) + _varint(len(value)) + value


def _xor_open_id(open_id):
    raw = open_id.encode('utf-8')
    return bytes(value ^ _XOR_KEY[i % len(_XOR_KEY)] for i, value in enumerate(raw))


def major_register_plain(name, token, open_id, registration_version=SOURCE_REGISTER_VERSION):
    fields = ((1, name), (2, token), (3, open_id), (5, 102000007), (6, 4),
              (7, 1), (13, 1), (14, _xor_open_id(open_id)), (15, SOURCE_LANGUAGE),
              (16, 2), (20, registration_version), (21, 1), (22, SOURCE_FIELD_22))
    return b''.join(_field_int(number, value) if isinstance(value, int)
                    else _field_bytes(number, value) for number, value in fields)


def newbie_choice_plain(account_id):
    return _field_int(1, int(account_id)) + _field_int(2, 1) + _field_int(3, 3)


def _read_varint(data, offset):
    result = 0
    for i in range(10):
        if offset >= len(data):
            raise ValueError('truncated varint')
        byte = data[offset]; offset += 1
        if i == 9 and byte > 1:
            raise ValueError('varint overflow')
        result |= (byte & 127) << (7 * i)
        if byte < 128:
            return result, offset
    raise ValueError('overlong varint')


def _major_account_id(data):
    if not isinstance(data, bytes) or len(data) > 1_000_000:
        raise GuestStageError('MajorRegister', 'invalid response')
    pos, found = 0, None
    try:
        while pos < len(data):
            tag, pos = _read_varint(data, pos)
            number, wire = tag >> 3, tag & 7
            if number == 0:
                raise ValueError('invalid field')
            if wire == 0:
                value, pos = _read_varint(data, pos)
            elif wire in (1, 5):
                size = 8 if wire == 1 else 4
                if pos + size > len(data): raise ValueError('truncated fixed field')
                value = data[pos:pos + size]; pos += size
            elif wire == 2:
                size, pos = _read_varint(data, pos)
                if size > len(data) - pos: raise ValueError('truncated field')
                value = data[pos:pos + size]; pos += size
            else:
                raise ValueError('unsupported wire type')
            if number == 3:
                if found is not None: raise ValueError('duplicate account ID')
                if isinstance(value, bytes): value = value.decode('ascii')
                found = _uid(value, 'MajorRegister')
    except (ValueError, UnicodeDecodeError):
        raise GuestStageError('MajorRegister', 'invalid protobuf response') from None
    if found is None:
        raise GuestStageError('MajorRegister', 'account ID missing')
    return found


def _release(cfg):
    value = cfg.get('latest_release_version') or SOURCE_RELEASE
    value = str(value)
    if not value or len(value) > 24 or not all(c.isalnum() or c in '._-' for c in value):
        return SOURCE_RELEASE
    return value


def _version(cfg):
    # The original optional updater is not executed. Only an explicit
    # registration_version from existing configuration can replace the source
    # fallback; remote_version in this project is a separate login setting.
    value = str(cfg.get('registration_version') or SOURCE_REGISTER_VERSION)
    parts = value.split('.')
    if len(parts) != 3 or any(not p.isascii() or not p.isdigit() or len(p) > 4 for p in parts):
        return SOURCE_REGISTER_VERSION
    return value


def _game_headers(release):
    return {'Host': 'loginbp.ppmainecoonghj.com', 'User-Agent': UNITY_USER_AGENT,
            'Accept': '*/*', 'Accept-Encoding': 'deflate, gzip',
            'X-GA-SV': str(int(time.time())), 'Authorization': 'Bearer', 'X-GA': 'v1 1',
            'ReleaseVersion': release, 'Content-Type': 'application/x-www-form-urlencoded',
            'X-Unity-Version': '2018.4.12f1'}


def major_register(session, engine, name, token, open_id, cfg):
    plain = major_register_plain(name, token, open_id, _version(cfg))
    response = _request(session, 'POST', MAJOR_REGISTER_URL, 'MajorRegister', 30,
                        data=engine.enc_aes(plain), headers=_game_headers(_release(cfg)))
    return _major_account_id(response.content)


def newbie_choice(session, engine, account_id, cfg):
    _request(session, 'POST', NEWBIE_CHOICE_URL, 'NewbieChoice', 30,
             data=engine.enc_aes(newbie_choice_plain(account_id)), headers=_game_headers(_release(cfg)))


def _parse_game_message(body, constructor, valid, stage):
    # Mirror the existing parser's optional framing offsets, but do not trust
    # an arbitrary size, and never log or return the raw response.
    if not isinstance(body, bytes) or len(body) > 1_000_000:
        raise GuestStageError(stage, 'invalid protobuf response')
    offsets = [0] + ([64] if len(body) > 64 else [])
    offsets += [i for i in range(1, min(128, len(body))) if i != 64]
    for offset in offsets:
        try:
            message = constructor()
            message.ParseFromString(body[offset:])
            if valid(message):
                return message
        except Exception:
            pass
    raise GuestStageError(stage, 'invalid protobuf response')


def verified_major_login(session, engine, open_id, token, platform, cfg, region):
    """The baseline generator's optional login, with fixed TLS destinations."""
    selected = str(cfg.get('region') or region).upper()
    body = engine.build_major_login_pb2(open_id, token, platform, cfg['remote_version'],
                                        selected, cfg.get('country_code', 'IN'),
                                        cfg.get('lang', 'en'))
    if selected == 'IND':
        url = engine.major_login_profile.MAJOR_LOGIN_URL
        headers = engine.major_login_profile.major_login_headers()
        timeout = 30
    else:
        url = cfg['server_url'].rstrip('/') + '/MajorLogin'
        headers = _game_headers(cfg['latest_release_version'])
        headers.pop('Host')
        timeout = 20
    response = _request(session, 'POST', url, 'Login', timeout, data=body, headers=headers)
    parsed = _parse_game_message(response.content, engine.MajorLoginResponse,
                                 lambda m: bool(m.token and m.account_id), 'Login')
    return {'account_id': parsed.account_id, 'jwt': parsed.token,
            'game_url': getattr(parsed, 'server_url', '') or cfg['server_url'],
            # Preserve whether the server actually provided a region rather
            # than inferring it from the requested configuration.
            'reported_region': getattr(parsed, 'lock_region', '')}


def verified_get_login_data(session, engine, open_id, token, platform, cfg, jwt, expected_account_id):
    body = engine.build_get_login_data_pb2(open_id, token, platform, cfg['remote_version'],
                                            jwt, cfg['client_url'], cfg.get('region', 'IND'),
                                            cfg.get('country_code', 'IN'), cfg.get('lang', 'en'))
    headers = _game_headers(cfg['latest_release_version'])
    headers.pop('Host')
    headers['Authorization'] = f'Bearer {jwt}'
    url = cfg['client_url'].rstrip('/') + '/GetLoginData'
    response = _request(session, 'POST', url, 'LoginData', 20, data=body, headers=headers)
    parsed = _parse_game_message(response.content, engine.PorTs_pb2.GetLoginData,
                                 lambda m: bool(m.AccountUID or m.Online_IP_Port), 'LoginData')
    # Some baseline-compatible responses contain only a server address. When
    # an account ID is supplied, do not accept data for a different account.
    if parsed.AccountUID and str(parsed.AccountUID) != str(expected_account_id):
        raise GuestStageError('LoginData', 'account ID mismatch')


def activate(session, uid, password, region):
    # The supplied source uses a GET query, so this service receives both
    # credentials. No game cookies are shared with the separate session.
    # RU is labelled CIS by that source; other unsupported choices are passed
    # through unchanged, without claiming that the service supports them.
    api_region = 'CIS' if region == 'RU' else region
    last = None
    for attempt in range(2):
        try:
            response = _request(session, 'GET', ACTIVATOR_URL, 'Activator', 25,
                                params={'uid': uid, 'password': password, 'region': api_region},
                                headers={'Accept': 'application/json'})
            data = _json(response, 'Activator')
            if data.get('success') is True:
                # As in the source, only presence is checked; no JWT signature
                # or region binding is independently verified.
                return _credential(data.get('jwt'), 'Activator', max_length=16384)
            if data.get('error') in ('auth_failed', 'login_failed', 'region_bind_rejected'):
                raise GuestStageError('Activator', 'activation rejected')
            raise GuestStageError('Activator', 'activation not confirmed')
        except GuestStageError as exc:
            last = exc
            if exc.detail == 'activation rejected' or attempt == 1:
                break
            time.sleep(1.0)
    raise last


def _open_private_append(path):
    path = Path(path)
    if path.is_symlink():
        raise OSError('account file must not be a symlink')
    flags = os.O_WRONLY | os.O_APPEND | os.O_CREAT
    if hasattr(os, 'O_NOFOLLOW'):
        flags |= os.O_NOFOLLOW
    if hasattr(os, 'O_NONBLOCK'):
        flags |= os.O_NONBLOCK
    fd = os.open(path, flags, 0o600)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise OSError('account file must be a regular file')
        if hasattr(os, 'fchmod'):
            os.fchmod(fd, 0o600)
        return fd
    except BaseException:
        os.close(fd)
        raise


def _preflight_store():
    # Check append and atomic-update directory permissions *before* registering
    # an account. Disk-full/interrupt races can still occur afterward.
    recovery = Path('accs_recovery.txt')
    if recovery.is_symlink() or (recovery.exists() and not recovery.is_file()):
        raise OSError('recovery account file must be a regular file, not a symlink')
    fd = _open_private_append('accs.txt')
    os.close(fd)
    # Duplicate checks and the atomic update must be able to read the files.
    # Fail before creating a guest if an existing store cannot be read.
    with _LOCK:
        load_accounts('accs.txt')
        load_accounts('accs_recovery.txt')
    fd, name = tempfile.mkstemp(prefix='.accs-check-', dir='.')
    os.close(fd)
    os.unlink(name)


def _account_line(account):
    return '|'.join(_clean(account.get(k, 4 if k == 'platform' else '')) for k in _FIELDS)


def _append_completed_atomically(account, filename):
    """Commit a complete account without leaving a partially written row."""
    path = Path(filename)
    uid = _clean(account.get('uid'))
    if not uid:
        raise ValueError('account uid is required')
    with _LOCK:
        if path.is_symlink() or (path.exists() and not path.is_file()):
            raise OSError('account file must be a regular file, not a symlink')
        if any(str(row.get('uid')) == uid for row in load_accounts(filename)):
            raise ValueError('duplicate account uid')
        previous = path.read_bytes() if path.exists() else b''
        if previous and not previous.endswith(b'\n'):
            previous += b'\n'
        line = (_account_line(account) + '\n').encode('utf-8')
        fd, temporary = tempfile.mkstemp(prefix='.accs-complete-', dir=str(path.parent))
        try:
            with os.fdopen(fd, 'wb') as stream:
                stream.write(previous)
                stream.write(line)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, path)
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)


def _save_completed(account):
    """Commit only after the caller has verified registration, login and data."""
    _append_completed_atomically(account, 'accs.txt')


def _save_completed_recovery(account):
    """Fallback only for a fully verified account when its main write failed."""
    with _RECOVERY_LOCK:
        fd = _open_private_append('accs_recovery.txt')
        os.close(fd)
        _append_completed_atomically(account, 'accs_recovery.txt')


def _reserve_uid(uid, coordinator):
    """Reject existing, concurrent, or already-attempted batch UIDs in memory."""
    with _UID_LOCK:
        if uid in _IN_FLIGHT_UIDS or (coordinator is not None and uid in coordinator._seen_uids):
            raise GuestStageError('Register', 'duplicate UID; refusing to process')
        with _LOCK:
            for filename in ('accs.txt', 'accs_recovery.txt'):
                path = Path(filename)
                if path.is_symlink() or (path.exists() and not path.is_file()):
                    raise OSError('account file must be a regular file, not a symlink')
                if any(str(row.get('uid')) == uid for row in load_accounts(filename)):
                    raise GuestStageError('Register', 'duplicate UID; refusing to process')
        _IN_FLIGHT_UIDS.add(uid)
        if coordinator is not None:
            coordinator._seen_uids.add(uid)


def _release_uid(uid):
    with _UID_LOCK:
        _IN_FLIGHT_UIDS.discard(uid)


def _reported_region(engine, login, requested):
    observed = login.get('reported_region')
    if isinstance(observed, str):
        observed = observed.upper().strip()
        if observed in engine.REGION_LIST:
            return observed, 'login response'
    # The existing parser does not verify JWT signatures. A JWT claim is
    # informative only, not independent proof of a region lock.
    claims = engine.decode_jwt_payload(login.get('jwt', ''))
    observed = claims.get('lock_region') if isinstance(claims, dict) else None
    if isinstance(observed, str):
        observed = observed.upper().strip()
        if observed in engine.REGION_LIST:
            return observed, 'unverified token claim'
    return requested, ''


def create_one_account(engine, index, total, cfg, custom_name=None, *, session_factory=None, coordinator=None):
    """Save only after MajorRegister, matching login and GetLoginData succeed.

    A failed or ambiguous attempt is not saved or repeated automatically. A
    guest may already exist on the server even if verification later fails.
    Activation is still attempted but is not required for saving, by choice.
    """
    tag = engine._tag(index, total)

    def log(message):
        # Every progress message is a complete, tagged line. Workers cannot
        # interleave partial output or a last-resort recovery record.
        _log_lines(f'  [{tag}] {message}')

    region = str(cfg.get('region') or cfg.get('country_code') or 'IND').upper().strip()
    if region not in engine.REGION_LIST:
        _log_lines(f'  X [{tag}] FAILED: invalid region')
        return None
    source_region = 'CIS' if region == 'RU' else region
    if source_region not in SOURCE_REGIONS:
        log(f'Warning: {region} is not listed in the supplied activator; binding may fail.')
    elif region == 'BR':
        log('Warning: the supplied program skipped its activator in BR ghost mode; BR support is unverified.')
    factory = session_factory or requests.Session
    game_session = activator_session = None
    uid = None
    uid_reserved = False
    try:
        try:
            _preflight_store()
        except Exception:
            _log_lines(f'  X [{tag}] FAILED: account store is not writable; no guest registered.')
            return None
        game_session = factory()
        game_session.trust_env = False
        activator_session = factory()
        activator_session.trust_env = False
        password = new_password()
        log('register...')
        register = lambda: register_guest(game_session, password, engine.SECRET)
        uid = coordinator.register(register) if coordinator is not None else register()
        _reserve_uid(uid, coordinator)
        uid_reserved = True
        log(f'uid={uid}')

        log('token...')
        access_token, open_id, platform = request_token(engine, tag, uid, password)
        log('token... ok')

        name = new_name(custom_name)
        log(f'nick... {name}')
        log('majreg...')
        major = lambda: major_register(game_session, engine, name, access_token, open_id, cfg)
        account_id = coordinator.major_register(major) if coordinator is not None else major()
        log('majreg... ok')
        try:
            newbie_choice(game_session, engine, account_id, cfg)
        except GuestStageError as exc:
            log(f'Warning: newbie choice not confirmed ({exc.detail}).')

        # The selected activator receives the new UID/password. Its failure is
        # not treated as success, but it is not required for saving by choice.
        activated_jwt = ''
        try:
            activated_jwt = activate(activator_session, uid, password, region)
        except GuestStageError:
            pass

        log('login...')
        observed, observed_evidence = region, ''
        try:
            login = verified_major_login(game_session, engine, open_id, access_token, platform, cfg, region)
            if _uid(login['account_id'], 'Login') != account_id:
                raise GuestStageError('Login', 'account ID mismatch')
            observed, observed_evidence = _reported_region(engine, login, region)
            cfg_use = cfg
            if observed != region:
                cfg_use = engine.build_region_cfg(observed)
                login = verified_major_login(game_session, engine, open_id, access_token, platform, cfg_use, observed)
                if _uid(login['account_id'], 'Login') != account_id:
                    raise GuestStageError('Login', 'account ID mismatch')
                second_region, second_evidence = _reported_region(engine, login, observed)
                if second_evidence and second_region != observed:
                    raise GuestStageError('Login', 'inconsistent reported region')
            jwt = _credential(login['jwt'], 'Login', max_length=16384)
            log('login... ok')
        except GuestStageError as exc:
            log(f'login... not confirmed ({exc.detail}); account not saved.')
            return None
        except Exception:
            log('login... not confirmed; account not saved.')
            return None

        try:
            verified_get_login_data(game_session, engine, open_id, access_token, platform, cfg_use, jwt, account_id)
            log('data... done')
        except GuestStageError as exc:
            log(f'data... not confirmed ({exc.detail}); account not saved.')
            return None
        except Exception:
            log('data... not confirmed; account not saved.')
            return None

        if observed_evidence and observed != region:
            # Report a different observed region, not a proof of binding.
            log(f'Region: requested {region}; {observed_evidence} reported {observed}.')
        complete = {'uid': uid, 'pass': password, 'name': name, 'region': observed,
                    'open_id': open_id, 'access_token': access_token, 'jwt': jwt,
                    'ingame_id': account_id, 'game_url': login.get('game_url') or cfg_use['server_url'],
                    'platform': platform}
        try:
            _save_completed(complete)
        except Exception:
            try:
                _save_completed_recovery(complete)
                log('CRITICAL: accs.txt write failed; the verified account was saved to private accs_recovery.txt.')
            except Exception:
                # This record reached every required check. Reveal it only as
                # a last resort if both writes failed; keep terminal logs private.
                _log_lines(f'  [{tag}] CRITICAL: all storage failed. Copy this sensitive verified recovery line to a private accs.txt:',
                           '  ' + _account_line(complete))
            return None
        return {'uid': uid, 'pass': password, 'name': name, 'ingame_id': account_id,
                'region': observed, 'region_report_source': observed_evidence,
                'activation_reported': bool(activated_jwt), 'login_succeeded': True}
    except AttemptCancelled:
        log('stopped before registration; no account saved.')
        return None
    except GuestStageError as exc:
        suffix = '; guest may exist on the server; incomplete account not saved' if uid else '; creation may be unknown; no account saved' if exc.stage == 'Register' else '; no account saved'
        _log_lines(f'  X [{tag}] FAILED: {exc}{suffix}')
        return None
    except Exception as exc:
        # Never stringify exceptions: they can contain credential-bearing URLs.
        suffix = '; guest may exist on the server; incomplete account not saved' if uid else '; no account saved'
        _log_lines(f'  X [{tag}] FAILED: {type(exc).__name__}{suffix}')
        return None
    finally:
        for session in (game_session, activator_session):
            if session is not None:
                try:
                    session.close()
                except Exception:
                    pass
        if uid_reserved:
            _release_uid(uid)
