# AsyncOpenAI Concurrency: the Hidden httpx Pool Cap

A fix for a silent throughput ceiling in asyncio LLM batch scorers built on the
OpenAI Python SDK (`AsyncOpenAI`, including OpenAI-compatible providers such as
DeepSeek). Batch scorers usually gate concurrency with an `asyncio.Semaphore(N)`,
but raising N above about 100 does nothing: the SDK's default httpx transport
caps its connection pool at `max_connections=100`, so excess tasks queue inside
httpx and never reach the provider. There is no error — just a flat throughput
curve. This skill explains the root cause and gives the two-line fix that lets a
larger semaphore actually take effect. It is one of a cluster of LLM-pipeline
methods skills for scoring research data at scale, and is self-contained.

## When to use

- Raising an `asyncio.Semaphore` above ~100 produces no throughput gain.
- A batch pipeline saturates near 100 in-flight requests despite a larger
  semaphore.
- You are planning a high-concurrency campaign against a provider with no hard
  rate limit (for example DeepSeek's fast chat model tolerates 2,000+ in flight).
- Requests-in-flight measured at the server never exceeds ~100.

## Using it in Claude Code and Codex

Install this folder at `~/.claude/skills/asyncopenai-concurrency-httpx-pool/` for
Claude Code or `~/.agents/skills/asyncopenai-concurrency-httpx-pool/` for Codex.
Both hosts discover it when a task involves diagnosing flat concurrency in an
asyncio OpenAI-SDK scorer or planning a high-concurrency batch run. Invoke it
explicitly with `/asyncopenai-concurrency-httpx-pool` in Claude Code or
`$asyncopenai-concurrency-httpx-pool` in Codex.

## The fix

Size the httpx pool to match the semaphore when you construct the client — both
edits are required, because either alone caps the other:

```python
import asyncio
import httpx
from openai import AsyncOpenAI

CONCURRENCY = 2000
client = AsyncOpenAI(
    api_key=...,
    base_url="https://api.deepseek.com",
    http_client=httpx.AsyncClient(limits=httpx.Limits(
        max_connections=CONCURRENCY,
        max_keepalive_connections=CONCURRENCY)))
sem = asyncio.Semaphore(CONCURRENCY)
```

Keep the per-request retry loop: at high concurrency transient failures are more
likely, and the retry envelope is what turns them into non-events. Throughput
should then scale with N rather than flatlining at the pool cap. In practice the
speedup is real but sub-linear — server-side queuing absorbs part of it — so
expect a large improvement rather than a proportional one.

## Requirements

Python with the OpenAI SDK (`openai`, providing `AsyncOpenAI`) and `httpx`, which
the SDK already depends on. No other packages are needed.

## Notes and limitations

- Not every provider allows this. Some enforce requests-per-minute or
  tokens-per-minute caps — check the provider's limits before sizing the pool and
  semaphore, since a provider without a hard rate limit is what makes very high
  concurrency safe.
- On Windows, the default asyncio proactor event loop handled 2,000 sockets
  without any ulimit-style tuning.
- Concurrency is a pure throughput knob: with temperature 0 and independent
  requests, per-request outputs are unchanged, so raising it mid-campaign does
  not create a scoring seam — unlike a model or prompt change (see the companion
  `llm-campaign-drift-gate` skill).
- When a run's plan changes scale, re-audit any hardcoded caps in the launch
  glue (a supervisor's max-hours or budget limit sized for an old plan can
  hard-kill a healthy run).
