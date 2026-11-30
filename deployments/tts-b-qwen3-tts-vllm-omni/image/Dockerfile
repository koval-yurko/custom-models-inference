# TTS-B: the thin own image (decision 2026-11-28, docs/research/13-tts-b-qwen3-tts-vllm-omni-modal.md).
# platform-modal accepts only own images in the repo models, so this image only re-tags the stock vLLM-Omni image.
# BASE comes from cloudbuild.yaml: vllm/vllm-omni:v0.34.0 (amd64, pinned digest) through the dockerhub proxy repo.
# The stock image has no ENTRYPOINT and no CMD: each platform starts `vllm serve ... --omni` itself.
ARG BASE
FROM ${BASE}
