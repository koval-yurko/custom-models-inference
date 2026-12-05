# LLM-A: the thin own image for Modal (user decision 2026-12-01). platform-modal accepts only own images in the repo
# models, so this image only re-tags the stock vLLM image. Vertex AI and Runpod keep the stock image of main.tf.
# BASE comes from cloudbuild.yaml: vllm/vllm-openai:v0.33.0 (amd64, pinned digest) through the dockerhub proxy repo.
# The Modal app removes the ENTRYPOINT and starts `vllm serve ...` (platform_options.modal.command) itself.
ARG BASE
FROM ${BASE}
# The logits processor for --logits-processors=gemma4_channel_guard:Gemma4ChannelGuard (see the file). It goes into
# the site-packages of the Python that runs vllm, so the import works without PYTHONPATH. check_guard.py runs it once.
COPY gemma4_channel_guard.py check_guard.py /tmp/
RUN python3 -c "import shutil, sysconfig; shutil.move('/tmp/gemma4_channel_guard.py', sysconfig.get_paths()['purelib'])" \
 && python3 /tmp/check_guard.py && rm /tmp/check_guard.py
