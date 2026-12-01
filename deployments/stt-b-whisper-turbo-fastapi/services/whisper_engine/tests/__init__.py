# The STT-B image also holds the STT-A package speech_engine (request checks, answer shape, HTTP app). The Dockerfile
# copies it; the tests find it in the STT-A service folder.
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[4] / "stt-a-qwen3-asr-diar" / "services" / "speech_engine"))
