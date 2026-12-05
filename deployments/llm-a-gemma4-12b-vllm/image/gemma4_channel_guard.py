"""vLLM logits processor: Gemma 4 may open its thinking channel only as the first generated token.

Why (issue koval-yurko/custom-models-inference#1, tested 2026-12-05 on Modal): the Gemma 4 turn format is
thought -> tool call -> tool response -> text. When a client asks for text first and a tool call after it, the model
writes the text and then repeats the empty block "<|channel>thought\n<channel|>" until max_tokens, and never writes
<|tool_call>. The same loop came once with enable_thinking=true. A ban on <|channel> (logit_bias {"100": -100}) after
the text gave the text and then the tool call in 3 of 3 runs. A thought block is valid only at the start of an
answer, so this processor bans <|channel> after the first generated token and keeps thinking mode working.

vLLM v0.33.0 runs Model Runner V2, so this uses the V2 interface (vllm.v1.worker.gpu.sample.logits_processor).
The frontend imports this module too, so torch is imported only inside apply().
Start: vllm serve ... --logits-processors=gemma4_channel_guard:Gemma4ChannelGuard
"""

from vllm.v1.worker.gpu.sample.logits_processor import LogitsProcessor

CHANNEL_ID = 100  # "<|channel>" in the Gemma 4 tokenizer (tokenizer.json added_tokens)


class Gemma4ChannelGuard(LogitsProcessor):
    def __init__(self, vllm_config, req_states):
        self.req_states = req_states

    def apply(self, logits, ctx):
        import torch

        # A row samples the token at pos + 1. Output tokens so far = pos + 1 - prompt_len, so the first output token
        # (pos + 1 == prompt_len) may still be <|channel>; every later one may not. All on device, no host sync.
        prompt_len = self.req_states.prompt_len.gpu.to(ctx.pos.device)[ctx.expanded_idx_mapping]
        later = (ctx.pos + 1) > prompt_len
        logits[:, CHANNEL_ID] = torch.where(later, float("-inf"), logits[:, CHANNEL_ID])
        return logits
