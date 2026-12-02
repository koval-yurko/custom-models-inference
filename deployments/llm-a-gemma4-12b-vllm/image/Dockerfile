# LLM-A: the thin own image for Modal (user decision 2026-12-01). platform-modal accepts only own images in the repo
# models, so this image only re-tags the stock vLLM image. Vertex AI and Runpod keep the stock image of main.tf.
# BASE comes from cloudbuild.yaml: vllm/vllm-openai:v0.33.0 (amd64, pinned digest) through the dockerhub proxy repo.
# The Modal app removes the ENTRYPOINT and starts `vllm serve ...` (platform_options.modal.command) itself.
ARG BASE
FROM ${BASE}
