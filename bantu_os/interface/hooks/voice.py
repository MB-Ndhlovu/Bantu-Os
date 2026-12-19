"""
Voice interface hooks (stub).
"""


class VoiceInterface:
    """Placeholder for future voice-based interactions."""

    def initialize(self) -> None:
        """Initialize audio I/O pipelines (to be implemented)."""

    def transcribe(self, audio_bytes: bytes) -> str:
        """Transcribe audio to text (to be implemented)."""
        try:
            # Optional whisper model via openai or faster-whisper. Not hard-required.
            # Here we just stub; real implementation can be wired later.
            # Example approach (not imported to avoid dependency):
            #   from faster_whisper import WhisperModel
            #   model = WhisperModel("base")
            #   segments, _ = model.transcribe(audio_bytes)
            #   return " ".join([s.text for s in segments])
            return ""
        except Exception:  # noqa: BLE001 - boundary catch
            return ""

    def synthesize(self, text: str) -> bytes:
        """Synthesize text to audio (to be implemented)."""
        try:
            # Optional Piper TTS or other TTS backend could be used.
            # Stubbed to avoid bringing the dependency.
            return b""
        except Exception:  # noqa: BLE001 - boundary catch
            return b""
