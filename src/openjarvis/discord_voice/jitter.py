"""Put received voice packets back in order without throwing any away.

discord-ext-voice-recv keeps at most 10 packets (0.2 s) per speaker and drops
the oldest when more arrive at once; when one packet is late it plays the next
and drops everything else it holds. Network hiccups deliver a second of speech
in one burst, so whole words went missing and speech recognition garbled the
request or never saw the wake word.
"""

from __future__ import annotations

from typing import Any, Dict, Optional

_WRAP = 65536  # RTP sequence numbers are 16-bit


class SequenceJitterBuffer:
    """Drop-in for voice_recv's ``HeapJitterBuffer``, ordered by sequence.

    Packets come out as soon as they are next in line. A missing one is waited
    for until ``max_waiting`` later packets are held, then skipped.
    """

    def __init__(self, max_waiting: int = 5, restart_after: int = 25) -> None:
        self._max_waiting = max_waiting
        # This many "old" packets in a row mean the sender restarted its
        # numbering, not that they are late.
        self._restart_after = restart_after
        self.reset()

    def reset(self) -> None:
        self._packets: Dict[int, Any] = {}
        self._last: Optional[int] = None
        self._old_in_a_row = 0

    def __len__(self) -> int:
        return len(self._packets)

    def push(self, packet: Any) -> bool:
        """Add a packet; False when it came too late to be played."""
        ahead = 1 if self._last is None else (packet.sequence - self._last) % _WRAP
        if ahead == 0 or ahead > _WRAP // 2:
            self._old_in_a_row += 1
            if self._old_in_a_row < self._restart_after:
                return False
            self.reset()
        self._old_in_a_row = 0
        self._packets[packet.sequence] = packet
        return True

    def _next_sequence(self) -> Optional[int]:
        """Sequence number of the packet to play now, if there is one."""
        if not self._packets:
            return None
        if self._last is None:
            return next(iter(self._packets))
        following = (self._last + 1) % _WRAP
        if following in self._packets:
            return following
        if len(self._packets) < self._max_waiting:
            return None
        last = self._last
        return min(self._packets, key=lambda seq: (seq - last) % _WRAP)

    def peek(self, *, all: bool = False) -> Optional[Any]:
        sequence = self._next_sequence()
        return None if sequence is None else self._packets[sequence]

    def peek_next(self) -> Optional[Any]:
        return self.peek()

    def pop(self, *, timeout: Optional[float] = 0) -> Optional[Any]:
        sequence = self._next_sequence()
        if sequence is None:
            return None
        self._last = sequence
        return self._packets.pop(sequence)
