# STT-B: Whisper large-v3-turbo (faster-whisper, float16) + Pyannote community-1 on 1 L4.
# Build context: the repo root (cloudbuild.yaml, .gcloudignore), because the image also holds shared/speech_engine.
# Base: torch 2.9.1 (the torch line of STT-A, for pyannote.audio 4.1.1), CUDA 12.8 (CTranslate2 release wheels are
# CUDA 12 builds), cuDNN 9 (CTranslate2 4.5+ needs it).
FROM pytorch/pytorch:2.9.1-cuda12.8-cudnn9-runtime

# ffmpeg decodes mp3, m4a, ogg, webm and the other Gemini audio types.
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg && rm -rf /var/lib/apt/lists/*

WORKDIR /srv
COPY deployments/stt-b-whisper-turbo-fastapi/services/whisper_engine/requirements.txt .
RUN pip freeze | grep -iE '^(torch|torchaudio|torchvision)==' > /tmp/base.txt \
    && pip install --no-cache-dir -c /tmp/base.txt -r requirements.txt

# CTranslate2 loads cuBLAS and cuDNN from the library path. The torch wheels keep them in site-packages/nvidia/*/lib,
# so add those folders to the loader config. Then fail the build here, not at the first GPU start, if a library of
# CTranslate2 is missing (libcuda.so.1 is the driver: only the GPU host has it).
RUN python3 -c "import glob, site; print('\n'.join(sorted(glob.glob(site.getsitepackages()[0] + '/nvidia/*/lib'))))" \
      > /etc/ld.so.conf.d/nvidia-pip.conf && ldconfig \
    && for f in $(python3 -c "import ctranslate2, glob, os; d = os.path.dirname(ctranslate2.__file__); print(' '.join(glob.glob(d + '/*.so*') + glob.glob(d + '.libs/*.so*')))"); do \
         if ldd "$f" | grep 'not found' | grep -v 'libcuda.so'; then echo "missing library for $f"; exit 1; fi; done \
    && python3 -c "import torch, ctranslate2, faster_whisper, pyannote.audio, websockets, transformers; print('torch', torch.__version__, 'ctranslate2', ctranslate2.__version__, 'faster_whisper', faster_whisper.__version__, 'pyannote', pyannote.audio.__version__)"

# Whisper large-v3-turbo in CTranslate2 format (MIT, 1.62 GB, not gated), pinned to 1 commit. The repo moved from
# mobiuslabsgmbh/ to dropbox-dash/ (Hugging Face redirects the old name).
RUN python3 -c "from huggingface_hub import snapshot_download; snapshot_download(repo_id='dropbox-dash/faster-whisper-large-v3-turbo', revision='0a363e9161cbc7ed1431c9597a8ceaf0c4f78fcf', local_dir='/opt/whisper')" \
    && rm -rf /opt/whisper/.cache

# Nemotron 3 Diarization (OpenMDW-1.1, 100M parameters, not gated) for /v1/listen/speakers, pinned to 1 commit. Only the
# Transformers files (about 0.4 GB); the .nemo and .gguf copies of the repo are not needed.
RUN python3 -c "from huggingface_hub import snapshot_download; snapshot_download(repo_id='nvidia/Nemotron-3-Diarization', revision='52a432672732425e4c19765b9fec9b5810e6f4ba', local_dir='/opt/nemotron-diar', allow_patterns=['config.json', 'processor_config.json', 'model.safetensors'])" \
    && rm -rf /opt/nemotron-diar/.cache

COPY shared/speech_engine/speech_engine/ speech_engine/
COPY deployments/stt-b-whisper-turbo-fastapi/services/whisper_engine/whisper_engine/ whisper_engine/
# Pyannote comes from GCS (AIP_STORAGE_URI) or a volume (MODEL), never from the Hugging Face Hub.
ENV HF_HUB_OFFLINE=1 WHISPER_DIR=/opt/whisper DIAR_DIR=/opt/nemotron-diar

# 1 process, 1 Uvicorn worker: each process loads the models again. whisper_engine.main reads PORT or AIP_HTTP_PORT.
ENTRYPOINT ["python3", "-m", "whisper_engine.main"]
