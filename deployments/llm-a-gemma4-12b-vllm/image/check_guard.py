"""Build-time self-check of gemma4_channel_guard (runs in the image, CPU only)."""
from types import SimpleNamespace as NS

import torch
from vllm.v1.worker.gpu.sample.logits_processor import LogitsProcessor

from gemma4_channel_guard import CHANNEL_ID, Gemma4ChannelGuard

assert issubclass(Gemma4ChannelGuard, LogitsProcessor)  # vLLM rejects other classes at start
guard = Gemma4ChannelGuard(None, NS(prompt_len=NS(gpu=torch.tensor([10, 20]))))
# row 0: slot 0 samples its first output token (pos 9); row 1: slot 1 samples its 3rd output token (pos 21)
ctx = NS(pos=torch.tensor([9, 21]), expanded_idx_mapping=torch.tensor([0, 1]))
out = guard.apply(torch.zeros(2, 200), ctx)
assert out[0, CHANNEL_ID] == 0 and out[1, CHANNEL_ID] == float("-inf") and out[1, CHANNEL_ID + 1] == 0, out
print("gemma4_channel_guard: ok")
