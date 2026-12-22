# The STT-B image also holds the shared package speech_engine (request checks, answer shape, HTTP app). The Dockerfile
# copies it; the tests find it in shared/speech_engine/.
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[5] / "shared" / "speech_engine"))
