"""Decrypt received voice under Discord's DAVE end-to-end encryption.

discord.py 2.7 keeps a DAVE session for the voice connection and uses it to
encrypt what the bot sends. ``discord-ext-voice-recv`` predates DAVE and only
removes the transport encryption, which leaves E2EE Opus frames the decoder
cannot read. ``install`` adds the missing step: after transport decryption,
each frame is decrypted with the same session for the user who sent it.
"""

from __future__ import annotations

import logging
from typing import Any, Optional

logger = logging.getLogger(__name__)

OPUS_SILENCE = b"\xf8\xff\xfe"
# Every DAVE-encrypted frame ends with this marker; plain Opus does not.
DAVE_MAGIC = b"\xfa\xfa"


def decrypt_frame(state: Any, user_id: Optional[int], data: bytes) -> Optional[bytes]:
    """Return the playable Opus frame, or None when it cannot be decrypted."""
    session = getattr(state, "dave_session", None)
    if (
        not data
        or data == OPUS_SILENCE
        or session is None
        or not getattr(state, "dave_protocol_version", 0)
    ):
        return data
    if user_id is None:
        return None
    import davey

    try:
        return bytes(session.decrypt(user_id, davey.MediaType.audio, data))
    except Exception as exc:
        # Clients send some frames (comfort noise, DTX) as plain Opus. They
        # are still protected by the transport encryption; dropping them
        # punches holes in words and garbles recognition.
        if "Unencrypted" in str(exc):
            return data
        try:
            # Passthrough is for plain frames sent around a key change; a frame
            # still carrying the E2EE marker would reach the Opus decoder as
            # garbage.
            if session.can_passthrough(user_id) and not data.endswith(DAVE_MAGIC):
                return data
        except Exception:  # noqa: BLE001
            pass
        logger.debug("DAVE decrypt failed for user %s", user_id, exc_info=True)
        return None


def status(state: Any) -> tuple[Optional[bool], set[int]]:
    """(session ready, user IDs in the group); ready is None without DAVE."""
    session = getattr(state, "dave_session", None)
    if session is None or not getattr(state, "dave_protocol_version", 0):
        return None, set()
    try:
        # davey 0.1 returns the IDs as strings.
        return bool(session.ready), {int(uid) for uid in session.get_user_ids()}
    except Exception:  # noqa: BLE001
        return False, set()


def describe(state: Any, user_id: int) -> str:
    """One log line about the DAVE session: never includes key material."""
    session = getattr(state, "dave_session", None)
    version = getattr(state, "dave_protocol_version", 0)
    if session is None or not version:
        return f"DAVE off (protocol {version})"
    ready, members = status(state)
    parts = [
        f"DAVE v{version}",
        f"ready={ready}",
        f"user_in_group={user_id in members}",
    ]
    try:
        enc = session.get_encryption_stats()
        if enc is not None:
            parts.append(f"sent ok={enc.successes} fail={enc.failures}")
        dec = session.get_decryption_stats(user_id)
        if dec is not None:
            parts.append(
                f"recv ok={dec.successes} fail={dec.failures} "
                f"missing_keys={dec.missing_keys} passthrough={dec.passthroughs}"
            )
    except Exception:  # noqa: BLE001
        pass
    return ", ".join(parts)


def harden_receive() -> None:
    """Keep hearing the user through bad frames, bursts and reordering.

    discord-ext-voice-recv decodes every user's audio in a single thread and
    lets an ``OpusError`` ("corrupted stream") end that thread, so after the
    first bad frame the bot stops hearing anyone for the rest of the call.
    Its jitter buffer also discards packets that arrive in a burst or out of
    order; see :mod:`openjarvis.discord_voice.jitter`.
    """
    from discord.ext.voice_recv import opus as recv_opus
    from discord.opus import Decoder, OpusError

    from openjarvis.discord_voice.jitter import SequenceJitterBuffer

    if getattr(recv_opus.Decoder, "_jarvis_safe", False):
        return

    class SafeDecoder(Decoder):
        _jarvis_safe = True

        def decode(self, data: Optional[bytes], *, fec: bool = False) -> bytes:
            try:
                return super().decode(data, fec=fec)
            except OpusError:
                if data is None:
                    return b""
                logger.debug("Dropped an undecodable Opus frame")
                try:
                    return super().decode(None, fec=False)  # conceal the gap
                except OpusError:
                    return b""

    def next_packet(decoder: Any, timeout: float) -> Any:
        # The original flushes the buffer when the next packet is late.
        return decoder._buffer.pop()

    recv_opus.Decoder = SafeDecoder
    recv_opus.JitterBuffer = SequenceJitterBuffer
    recv_opus.PacketDecoder._get_next_packet = next_packet


def install(voice_client: Any) -> None:
    """Wrap the receive reader's RTP decryptor with DAVE decryption."""
    reader = getattr(voice_client, "_reader", None)
    if not reader:
        raise RuntimeError("voice client is not listening")
    decryptor = reader.decryptor
    transport_decrypt = decryptor.decrypt_rtp

    def decrypt_rtp(packet: Any) -> bytes:
        data = transport_decrypt(packet)
        user_id = voice_client._get_id_from_ssrc(packet.ssrc)
        frame = decrypt_frame(voice_client._connection, user_id, data)
        # The Opus decoder handles silence gracefully; garbage it does not.
        return OPUS_SILENCE if frame is None else frame

    decryptor.decrypt_rtp = decrypt_rtp
