"""Compact BR-ranked 447/448 content derived from the supplied startup PCAP.

No sockets, clocks, login requests or captured identities live here. Unknown
loading fields are explicit per-login inputs, not guessed constants. The
caller retains ownership of framing, the negotiated key/mask and reliable IDs.
"""
from collections.abc import Mapping
from dataclasses import dataclass
from ipaddress import IPv4Address
import re

BR_GAME_MODE = 1
BR_RANK_MODE = 2
TOKEN_SPLIT = 1060
# One prepare + one post is the sequence established by the supplied capture.
MAX_TWO_PART_TOKEN_BYTES = TOKEN_SPLIT * 2
OBSERVED_VERSION = ("2.133.21", "2019118527")


class BrRankStartupError(ValueError):
    """Invalid or unavailable compact startup data; messages omit input values."""


def _uint(value, name, *, positive=False):
    if type(value) is not int or not (int(positive) <= value < (1 << 64)):
        raise BrRankStartupError(f"{name} must be an unsigned 64-bit integer"
                                 + (" greater than zero" if positive else ""))
    return value


def _uleb(value):
    out = bytearray()
    while value >= 0x80:
        out.append((value & 0x7f) | 0x80)
        value >>= 7
    out.append(value)
    return bytes(out)


def _string(raw):
    if isinstance(raw, str):
        raw = raw.encode("ascii")
    return _uleb(len(raw) << 1) + raw


def _hex_block(value, size, name):
    if not isinstance(value, str) or re.fullmatch(r"[0-9a-fA-F]{%d}" % (size * 2), value) is None:
        raise BrRankStartupError(f"{name} must encode exactly {size} bytes as hex")
    return bytes.fromhex(value)


@dataclass(frozen=True, repr=False)
class BrRankLoading:
    """Explicit compact-448 metadata supplied by the current login producer.

    ``opaque_uvarint`` is the actual unsigned value on the wire. No timestamp
    interpretation, zigzag conversion or clock substitution is applied to it.
    ``opaque_text`` is intentionally not labelled a token, hash or device ID.
    The two profile blocks must belong to this client, not a copied identity.
    """
    client_version: str
    client_version_code: str
    profile_before_version: bytes
    profile_after_version: bytes
    opaque_uvarint: int
    reported_ip: str
    opaque_text: str

    def __post_init__(self):
        if (self.client_version, self.client_version_code) != OBSERVED_VERSION:
            raise BrRankStartupError("compact BR startup supports the observed 2.133.21 / 2019118527 profile only")
        for name, size in (("profile_before_version", 23), ("profile_after_version", 32)):
            value = getattr(self, name)
            if type(value) is not bytes or len(value) != size:
                raise BrRankStartupError(f"{name} must contain exactly {size} bytes")
        _uint(self.opaque_uvarint, "opaque_uvarint", positive=True)
        if not isinstance(self.reported_ip, str):
            raise BrRankStartupError("reported_ip must be an explicit IPv4 string")
        try:
            IPv4Address(self.reported_ip)
        except ValueError:
            raise BrRankStartupError("reported_ip must be an explicit IPv4 string") from None
        if (not isinstance(self.opaque_text, str) or len(self.opaque_text) != 64
                or not self.opaque_text.isascii()
                or any(not (33 <= ord(c) <= 126) for c in self.opaque_text)):
            raise BrRankStartupError("opaque_text must contain exactly 64 printable non-space ASCII characters")

    @classmethod
    def from_mapping(cls, data):
        required = {
            "client_version", "client_version_code", "profile_before_version_hex",
            "profile_after_version_hex", "opaque_uvarint", "reported_ip", "opaque_text",
        }
        if not isinstance(data, Mapping) or set(data) != required:
            # Do not echo arbitrary keys/values from a private input object.
            raise BrRankStartupError("br_rank_loading requires all seven documented fields and no extra fields")
        return cls(
            client_version=data["client_version"],
            client_version_code=data["client_version_code"],
            profile_before_version=_hex_block(data["profile_before_version_hex"], 23,
                                              "profile_before_version_hex"),
            profile_after_version=_hex_block(data["profile_after_version_hex"], 32,
                                             "profile_after_version_hex"),
            opaque_uvarint=data["opaque_uvarint"],
            reported_ip=data["reported_ip"],
            opaque_text=data["opaque_text"],
        )

    def require_client(self, client_version, client_version_code, region):
        if (client_version, client_version_code) != (self.client_version, self.client_version_code):
            raise BrRankStartupError("compact loading metadata does not match the selected client version")
        if str(region).upper() != "IND":
            raise BrRankStartupError("compact BR startup is established only for the supplied IND profile")


def split_token(token):
    """Observed 1,060-byte boundary; preserve every byte, including an empty tail.

    Longer-than-two-part inputs are rejected instead of inventing another
    prepare sequence or allowing reliable IDs to collide with gameplay.
    """
    if isinstance(token, str):
        try:
            raw = token.encode("ascii")
        except UnicodeEncodeError:
            raise BrRankStartupError("join token must be non-empty ASCII without whitespace") from None
    elif type(token) is bytes:
        raw = token
    else:
        raise BrRankStartupError("join token must be non-empty ASCII without whitespace")
    if not raw or any(c <= 32 or c > 126 for c in raw):
        raise BrRankStartupError("join token must be non-empty ASCII without whitespace")
    if len(raw) > MAX_TWO_PART_TOKEN_BYTES:
        raise BrRankStartupError("join token exceeds the supported two-part compact startup; no packets built")
    return raw[:TOKEN_SPLIT], raw[TOKEN_SPLIT:]


def build_bodies(token, account_id, match_id, loading, *, game_mode=BR_GAME_MODE,
                 match_mode=BR_RANK_MODE, map_id=1):
    """Return cmd-447 and compact cmd-448 plaintext with current match inputs.

    The first byte of the pre-version profile occupies the existing builder's
    map-ID position. Require agreement with the assignment; never overwrite it.
    The 02 00 bytes match the supplied ranked loading packet. No claim is made
    about every bit's semantics or server acceptance.
    """
    if not isinstance(loading, BrRankLoading):
        raise BrRankStartupError("loading must be validated BrRankLoading metadata")
    _uint(account_id, "account_id", positive=True)
    _uint(match_id, "match_id", positive=True)
    if type(game_mode) is not int or game_mode != BR_GAME_MODE:
        raise BrRankStartupError("compact BR loading requires assigned game mode 1")
    if type(match_mode) is not int or match_mode != BR_RANK_MODE:
        raise BrRankStartupError("compact BR loading requires assigned ranked mode 2")
    if type(map_id) is not int or not (1 <= map_id <= 255) or loading.profile_before_version[0] != map_id:
        raise BrRankStartupError("compact loading profile does not match the assigned map")
    head, tail = split_token(token)
    body = (
        _uleb(account_id) + _uleb(match_id) + b"\x01\x01" + _uleb(match_id)
        + loading.profile_before_version
        + _string(loading.client_version) + _string(loading.client_version_code)
        + loading.profile_after_version + b"\x02\x00"
        + _uleb(loading.opaque_uvarint) + b"\x02\x00"
        + _string(loading.reported_ip) + _string(loading.opaque_text) + _string(tail)
    )
    return _string(head), body
