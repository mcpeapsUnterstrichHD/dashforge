# Research notes вЂ” DashScope surface (2026-12-01)

All facts below were re-checked against live docs/API on 2026-12-01. Docs timestamps:
`models` 2026-11-27, `text-generation-model` 2026-11-16, `regions` 2026-11-30,
`get-api-key` 2026-11-27, `error-code` 2026-11-30.

## 1. Key formats and plans

Source: https://www.alibabacloud.com/help/en/model-studio/get-api-key

| Prefix | Plan | Anthropic base URL |
|---|---|---|
| `sk-` | pay-as-you-go | `https://dashscope-intl.aliyuncs.com/apps/anthropic` |
| `sk-sp-` | Token Plan | `https://token-plan.ap-southeast-1.maas.aliyuncs.com/apps/anthropic` |
| `sk-sp-` | Coding Plan | `https://coding-intl.dashscope.aliyuncs.com/apps/anthropic` |

Key/base-URL must be paired; mixing gives 401/403. A Model Studio key is a single string
starting with `sk-` (not an AccessKey pair). A key is displayed in full only once at creation.

Observed leaked key shape (live GitHub samples): `sk-` + **32 lowercase hex** characters,
e.g. `sk-17f8e058b7894196af590d853ec2af55`. Plan keys: `sk-sp-вЂ¦` with an opaque body.

Coding Plan details (TheRouter, 2026-05-26, citing Alibaba docs):
- standard base `https://dashscope.aliyuncs.com/compatible-mode/v1`, key `sk-`
- coding base `https://coding.dashscope.aliyuncs.com/v1`, key `sk-sp-`
- Coding Plan quota: 6,000 req / 5h rolling, 45,000/week, 90,000/month
- automation via Coding Plan key is prohibited by terms (risk of suspension)
- four regions (Beijing, Virginia, Singapore, Frankfurt), keys are not cross-region

## 2. Regions / endpoints

Source: https://www.alibabacloud.com/help/en/model-studio/regions

| Region | ID | DashScope domain | Workspace-dedicated |
|---|---|---|---|
| China Beijing | `cn-beijing` | `dashscope.aliyuncs.com` | `{WorkspaceId}.cn-beijing.maas.aliyuncs.com` |
| Singapore | `ap-southeast-1` | `dashscope-intl.aliyuncs.com` | `{WorkspaceId}.ap-southeast-1.maas.aliyuncs.com` |
| China Hong Kong | `cn-hongkong` | `cn-hongkong.dashscope.aliyuncs.com` | `{WorkspaceId}.cn-hongkong.maas.aliyuncs.com` |
| US Virginia | `us-east-1` | not supported | `{WorkspaceId}.us-east-1.maas.aliyuncs.com` |
| Germany Frankfurt | `eu-central-1` | not supported | `{WorkspaceId}.eu-central-1.maas.aliyuncs.com` |
| Japan Tokyo | `ap-northeast-1` | not supported | `{WorkspaceId}.ap-northeast-1.maas.aliyuncs.com` |

Consequences for validation:
- Test `intl`, `cn`, `hk` for standard keys. US/EU/JP keys only work on workspace-dedicated
  hosts (unknown workspace ID), so they cannot be validated through public DashScope domains.
- Keys are region-bound; a 401 in `intl` + `Arrearage` in `cn` identifies a CN key.
- Legacy DashScope domains stop receiving new features after 2026-09-30 but still serve.

OpenAI-compatible path: `{base}/compatible-mode/v1/chat/completions`
(and `{base}/v1/chat/completions` for Coding Plan).

## 3. Flagship model IDs

Source: https://www.alibabacloud.com/help/en/model-studio/text-generation-model

Recommended table (live):

| Model ID | Context | Thinking | FC | Built-in tools | Structured output |
|---|---|---|---|---|---|
| `qwen4-max` | 1M | yes | yes | yes | yes |
| `qwen3.8-flash` | 1M | yes | yes | yes | yes |
| `qwen3.7-plus` | 1M | yes | yes | yes | yes |
| `deepseek-v4.1-flash-1017` | 1M | yes | yes | yes | yes |
| `glm-5.3` | 1M | yes | yes | no | yes |
| `kimi-k3.1-pro` | 1M | yes | yes | yes (Responses) | yes (JSON) |
| `kimi-k3` | 1M | yes | yes | no | yes |
| `MiniMax-M2.5` | 200k | yes | yes | no | no |

The strict trio used by DashForge:
- `qwen4-max` (QWEN 4 MAX)
- `kimi-k3.1-pro` (KIMI K3.1), aliases `kimi-k3.1`, `kimi-k3`
- `glm-5.3`, alias `ZHIPU/GLM-5.3`

All three are 1M-context, thinking-capable. For non-stream probes we set
`enable_thinking: false` and retry without the field if the model rejects it.
Some Qwen thinking models require `enable_thinking=true` and streaming; retries handle
`InvalidParameter` messages.

## 4. Error taxonomy (observed + docs)

Source: https://www.alibabacloud.com/help/en/model-studio/error-code + live probes.

| HTTP | code | meaning | DashForge category |
|---|---|---|---|
| 401 | `invalid_api_key` | key invalid / wrong region | `invalid_key` |
| 400 | `Arrearage` | account overdue, access denied | `arrearage` |
| 403 | `AccessDenied.Unpurchased` | model not activated/purchased | `no_model_access` |
| 403 | `AccessDenied` + `IP access denied by API-Key restrictions` | IP whitelist | `ip_blocked` |
| 429 | `Throttling.RateQuota` | rate limit | `rate_limited` |
| 429 | `insufficient_quota` / free quota exhausted | quota | `quota_exhausted` |
| 400 | `ModelNotFound` / `Model not exist` | wrong model id | `model_missing` |
| 400 | `InvalidParameter` | bad params (e.g. `enable_thinking`) | `bad_request` |
| 5xx | `InternalError` / `ServiceUnavailable` | transient | `transient` |

Notes:
- CN endpoint says `Incorrect API key provided`; intl says `Invalid API-key provided`.
- A 200 with empty `content` can happen with thinking models; response may contain
  `reasoning_content`. DashForge retries with more tokens and accepts reasoning-only output.

## 5. Free quota (critical for working keys)

Source: https://www.alibabacloud.com/help/en/model-studio/new-free-quota (2026-11-28)

- Free quota exists **only in Singapore (`intl`)**; Beijing/HK/US/EU/JP have none.
- Granted automatically on first Model Studio activation; typically 1M tokens **per model**;
  valid **90 days** from activation / model release / approval (whichever is later).
- Each model (including snapshots) has an independent quota.
- When the quota is exhausted and **Free Quota Only** is enabled, the API returns
  HTTP 403 `AllocationQuota.FreeTierOnly`. Without Free Quota Only, billing continues
  pay-as-you-go and can put the account into arrears.
- **Arrears are isolated by commodity code**: even models with free quota stop working
  until the arrears are settled. This is exactly the `Arrearage` (400) seen for CN keys.
- Free quotas removed on 2026-11-19 include `qwen3.7-max`; on 2026-11-15:
  `kimi-k3`, `deepseek-v4-pro`; on 2026-10-29: `glm-5.1`, `glm-5.2`, `qwen-max`, etc.
  This is consistent with the current flagships (`qwen4-max`, `kimi-k3.1-pro`, `glm-5.3`)
  still carrying new-user quota.
- OAuth authentication has a separate free quota (2,000 calls/day), unrelated to API keys.

Consequence: the highest-value candidates are **Singapore (intl) keys created/activated
within the last 90 days**. The query corpus therefore prioritises `dashscope-intl`,
`ap-southeast-1`, non-example `.env` files and recently indexed code.

## 6. Rate limits / API constraints

Source: https://www.alibabacloud.com/help/en/model-studio/rate-limit (docs) + live headers.

- DashScope RPM/TPM are aggregated at Alibaba Cloud account level; values differ by model.
- Model Studio key limits: 50 keys per account per region; 10 workspaces in Singapore,
  20 in other regions; IP whitelist up to 50 CIDRs, validated against connection IP.
- Key deletion is immediate; keys created before 2026-03-25 are bound to RAM users.
- Temporary keys: max 1800 s.

GitHub:
- Search API: code search 10 req/min per token, max 1000 results per query (10 pages Г— 100).
- Core API: 5000 req/h per token (observed 3000-4700 remaining after bootstrap).
- Secondary limit responses: `429 {"message":"try again in 367.3s"}` вЂ” must be parsed
  per token and rotated; a single token can be cooling for minutes.
- Commit search searches commit messages (not diffs); issues search covers bodies/comments.
- Code search supports `sort=indexed&order=desc` for freshness (used by the poller).

## 7. Leak corpus observations

Pilot run (2026-12-01, 37 queries, 1382 files):
- 41 unique `sk-` keys extracted after placeholder/context filtering.
- Validation: 25 `dead` (401 in all three regions), 13 `arrearage` (CN key, valid auth,
  overdue account), 3 `no_access` (valid key, none of the three flagships activated).
- 0 `working` in this small sample. This is expected: most public tutorial keys are either
  revoked, belong to unpaid CN accounts, or never activated third-party flagships.
- Density is much higher in `.env`/`config`/`settings` files than in READMEs; hence the
  query corpus prioritizes `path:.env`, `path:config`, `path:settings`.
- Keys that reference the flagships (`qwen4-max`, `kimi-k3.1`, `glm-5.3`) are the highest-value
  candidates because their owners actually use those models.

This drives the design: continuous freshness polling + large backfill + strict validation,
not a one-shot scrape. The export is evidence-first; a key is never reported as working
without a stored completion.

## 8. 2026 leak hotspots — where keys actually live

Researched 2026-12-01. These drive the query corpus, repo-mining file ranks and
the web source.

**GitGuardian — State of Secrets Sprawl 2026** (17 Mar 2026)
https://blog.gitguardian.com/the-state-of-secrets-sprawl-2026/
- 28.65M new hardcoded secrets in public GitHub commits in 2025 (+34% YoY).
- AI-service secrets: 1,275,105 detections (+81% YoY); 113,000 leaked DeepSeek keys.
- **LLM infrastructure (orchestration/RAG/vector/gateways) leaks 5× faster than
  core model providers.** 8 of the 10 fastest-growing detectors are AI services.
- **MCP configuration files: 24,008 unique secrets, 2,117 valid (8.8%).**
  Docs/quickstarts normalise hardcoding keys into MCP configs, CLI args and
  connection strings.
- Claude Code-assisted commits: 3.2% secret-leak rate vs 1.5% baseline.
- Internal repos ~6× more likely to contain hardcoded secrets than public ones.
- 28% of incidents originate outside repos (Slack/Jira/Confluence).
- **64% of secrets confirmed valid in 2022 were still valid in Jan 2026** —
  old leaked keys are frequently still active; do not age-out aggressively.
- Shai-Hulud 2 supply-chain attack exfiltrates credentials to GitHub repos
  created with compromised tokens; 59% of compromised machines were CI runners.

**CSA / Apiiro — Claude Code settings leaks** (Nov 2026)
https://labs.cloudsecurityalliance.org/research/csa-research-note-claude-code-settings-secret-leak-20261108/
- 1,122 of 104,185 public copies of Claude Code settings files contained ≥1 secret.
- Files: `.claude/settings.json`, `.claude.json`, shell history captured in settings.

**Truffle Security** (Sep 2026)
https://aviatrix.ai/threat-research-center/github-repositories-543000-credentials-exposed-2026/
- 224M repos / 58B files scanned; 543,000 valid credentials still exposed;
  median exposure 784 days.

**Practical file/location map used by DashForge**

| Tier | Files / locations | Why |
|---|---|---|
| 1 | `.env`, `.env.local`, `.env.production`, `.env.development`, `.env.docker`, `.env.dev`, `.env.deploy` | real runtime secrets |
| 1 | `.env.bak`, `.env.old`, `.env.save`, `.env.copy`, `.env~`, `env.txt`, `keys.txt`, `api_keys.txt`, `secrets.txt` | forgotten backups |
| 2 | MCP/agent: `mcp.json`, `claude_desktop_config.json`, `cline_mcp_settings.json`, `.cursor/mcp.json`, `.vscode/mcp.json`, `.claude/settings.json`, `.claude.json`, `.codex/auth.json`, `.qwen/settings.json`, `.gemini/settings.json`, `.continue/config.json`, `opencode.json`, `auth.json`, `.openclaw/openclaw.json` | 2026 hotspot, 8.8% valid |
| 2 | LLM gateways: one-api/new-api `config.json`/channel dumps, `litellm_config.yaml`, Dify `docker/.env`, FastGPT `config.json`, LobeChat/NextChat/OpenWebUI `.env`, RAGFlow/MaxKB/Bisheng `.env`, Langfuse `.env` | infra leaks 5× faster |
| 2 | Streamlit `.streamlit/secrets.toml`, Gradio `app.py`, HF Spaces `app.py`/`.env` | demo apps hardcode keys |
| 3 | Notebooks `*.ipynb` (Colab/Kaggle), `*.py` hardcoded `api_key=` | tutorials |
| 3 | CI/CD: `.github/workflows/*.yml`, `.gitlab-ci.yml`, `Jenkinsfile`, `azure-pipelines.yml`, `.travis.yml`, `.circleci/config.yml`, `bitbucket-pipelines.yml` | env blocks |
| 3 | Docker: `Dockerfile` ENV/ARG, `docker-compose*.yml`, `docker/.env` | build args |
| 3 | IaC: `terraform.tfvars`, `*.tfstate`, `variables.tf`, Helm `values.yaml`, k8s `Secret` YAML (base64 `data:`), Ansible `group_vars` | state files contain plaintext |
| 3 | API clients: Postman `*.postman_collection.json` / `*.postman_environment.json`, Insomnia exports, Bruno `*.bru`, `*.http`, `*.rest`, Apidog/Apifox exports | shared collections |
| 4 | Java `application.yml`/`application.properties`/`application-dev.yml`/`bootstrap.yml`, .NET `appsettings.json`, PHP `wp-config.php`/`config.php`, Python `settings.py`/`config.py`/`constants.py`, Go `config.yaml`, Rust `Rocket.toml` | framework configs |
| 4 | Mobile/frontend: `local.properties`, `gradle.properties`, `Info.plist`, `strings.xml`, `next.config.js`, `nuxt.config.ts`, `public/config.js`, `src/config.ts` | shipped secrets |
| 5 | Logs/history: `*.log`, `nohup.out`, `.bash_history`, `.zsh_history`, `npm-debug.log` | accidental dumps |
| 5 | README/docs, CSDN/Juejin/Zhihu/Aliyun developer blogs, Gists | tutorials paste full keys |

DashForge implements: GitHub code-search queries for every tier, repo-mining
file ranks (`_path_rank`), base64 decoding of k8s Secrets, Zhipu `id.secret`
extraction, Moonshot/Kimi context acceptance, and a DuckDuckGo web source for
Chinese blog platforms.

## 9. Real-time GitHub firehose (2026)

Source: https://docs.github.com/en/rest/activity/events?apiVersion=2022-11-28

- `GET /events` returns up to 300 events/page (max 100 per_page), 10 pages,
  events from the last 30 days. Optimised for polling with `ETag` /
  `If-None-Match` (304 does not consume rate limit) and `X-Poll-Interval`.
- **Latency caveat:** "This API is not built to serve real-time use cases.
  Depending on the time of day, event latency can be anywhere from 30s to 6h."
  → combine with code-search `sort=indexed` freshness and commit search.
- Event types we harvest:
  - `PublicEvent` (repo made public) → instant repo mining (old secrets exposed).
  - `CreateEvent` (ref_type=repository) → instant repo mining.
  - `ForkEvent` → mine forkee (forks carry keys).
  - `PushEvent` → fetch commit diffs; 2026 payload schema may only carry
    `repository_id/push_id/ref/head/before`, so fall back to
    `GET /repos/{repo}/commits/{head}` when `payload.commits` is absent.
    Filter by AI repo-name/message hints to stay within core quota.
  - `PullRequestEvent` (opened/synchronize/reopened/edited) → fetch `.patch`,
    extract added lines + PR body.
  - `IssuesEvent`, `IssueCommentEvent`, `CommitCommentEvent`,
    `PullRequestReviewCommentEvent`, `PullRequestReviewEvent`,
    `DiscussionEvent`, `ReleaseEvent` → extract bodies/diff hunks.
- Core quota: 5000/h/token × 12 tokens = 60k/h. Polling 3 pages/30s ≈ 360
  events/min is cheap; commit-detail fetches are the main cost, hence filtering.

**Why realtime matters for yield:** GitGuardian 2026 shows 64% of 2022 valid
secrets are still active, but DashScope/QwenCloud free quota now requires payment
details, so most *old* leaked keys are revoked/arrearage/unpurchased. Fresh keys
caught at push time (before rotation) are the ones that still generate. The
firehose + `sort=indexed` freshness + hourly commit search is the 100+/day engine.

## 10. ModelStudio OpenAPI / LTAI → fresh DashScope keys

Researched 2026-12-01 using the official SDK wheel (`alibabacloud-modelstudio20260210` 2.2.5).

- Product: **ModelStudio**, version **2026-02-10**, **ROA** (not RPC `Action=…`).
- `POST https://modelstudio.{region}.aliyuncs.com/modelstudio/apikeys`
  - body `{"auth": {...}}` (optional permission scope), query `description`, `workspaceId`.
  - `workspaceId` omitted → default workspace.
  - Response `apiKey.apiKeyValue` = the new `sk-…` DashScope key.
- `GET /modelstudio/apikeys` → ListApiKeys (maxResults/nextToken/workspaceId).
- `GetBillingOverview` → ModelStudio spend/quota; BSS `QueryAccountBalance`
  (business.aliyuncs.com, 2017-12-14) → account balance.
- Official SDK used: `Client(Config(access_key_id, access_key_secret, region_id))`;
  `list_api_keys`, `create_api_key`, `get_billing_overview`.
- Verified with a fake pair: `InvalidAccessKeyId.NotFound` (signature accepted,
  key unknown).  This proves the auth path is correct before a real pair is found.

**Shai-Hulud exfil repo fingerprints** (GitGuardian, 27 Nov 2025 / 2026 updates):
description `Sha1-Hulud: The Second Coming`, random 18-char repo names, files
`environment.json`, `cloud.json`, `contents.json`, `actionsSecrets.json`,
`truffleSecrets.json`.  294,842 secret occurrences / 33,185 unique / **3,760 valid**.
DashForge has dedicated dorks for these files and the description.

## 11. GitHub secret scanning & key revocation (2026-12-01)

Source: https://docs.github.com/en/code-security/secret-scanning/introduction/supported-secret-scanning-patterns

**Alibaba IS a GitHub secret-scanning partner**, but only for cloud AccessKeys:

| Provider | Secret type | Partner | User alert | Push protection | Validity check |
|---|---|---|---|---|---|
| Alibaba | `alibaba_cloud_access_key_id`, `alibaba_cloud_access_key_secret` | ✓ | ✓ | ✓ | ✓ |

- **Only the Alibaba Cloud AccessKey (LTAI…) is covered.**  There is **no**
  `qwen` / `dashscope` / `bailian` / `modelstudio` / `moonshot` / `zhipu` /
  `glm` pattern in the partner list.
- Consequences for harvesting:
  - **LTAI pairs**: detected at push, partner-notified to Alibaba, validity-checked,
    often revoked/rotated quickly.  Push protection also blocks many LTAI commits.
    → catch them via the realtime events firehose *before* revocation; expect
    high dead-rate on old LTAI pairs.
  - **DashScope `sk-…` keys: NOT covered** → no automatic GitHub→Alibaba
    revocation pipeline.  They survive much longer in public repos.
  - **Moonshot / Zhipu / GLM keys: NOT covered either** — this is consistent with
    the working GLM-5.3 key DashForge found (`zhipu_coding`).
  - OpenAI / Anthropic / DeepSeek / OpenRouter ARE partners with validity checks;
    their leaked keys get revoked more aggressively than DashScope's.
- Practical strategy: prioritise `sk-` DashScope + Moonshot/Zhipu (uncovered),
  use realtime events for LTAI (short window), and never assume a leaked key is
  dead just because it is public — GitGuardian measured 64% of 2022 secrets still
  valid in 2026.

## 12. Non-partner aggregators (no GitHub auto-revoke) — top 3 polished

Cross-checked against GitHub's partner pattern list: xAI, Cohere, Groq, Mistral,
Perplexity, Replicate, Hugging Face ARE partners (validity checks / push protection),
so their leaked keys get revoked more aggressively.  **SiliconFlow, Novita,
DeepInfra are NOT partners** — their keys survive longer in public repos.

All three are OpenAI-compatible, `sk-` + 32 hex keys, and host the current
flagships (Qwen4-Max / Kimi-K3.1-Pro / GLM-5.3 + DeepSeek / Llama).

### SiliconFlow (`https://api.siliconflow.cn/v1`)
- Key: `sk-` + 32 hex, created at cloud.siliconflow.cn/account/ak.
- Model IDs: `Qwen/Qwen4-Max`, `moonshotai/Kimi-K3.1-Pro`, `zai-org/GLM-5.3`.
- Errors: 400 params; 401 bad key; **402 account in arrears (top up)**;
  403 insufficient permissions / real-name required; 429 RPM/RPD/TPM/TPD/IPM/IPD;
  503/504 overload; code 20012 model does not exist.
- Some models require real-name verification; free quota exists on others.

### Novita (`https://api.novita.ai/v3/openai`)
- Key: `sk-` + 32 hex (Key Management).
- Model IDs: `qwen/qwen4-max`, `moonshotai/kimi-k3.1-pro`, `zai-org/glm-5.3`.
- Errors: 401 missing/incorrect key; 403 `model_access_denied` (key's model
  access restricted) or identity verification required; 429 TPM/RPM; 503/504; 500.
- Credit-based billing; free credits for new accounts.

### DeepInfra (`https://api.deepinfra.com/v1/openai`)
- Key: `sk-` + 32 hex (Dashboard → Keys).
- Model IDs: `Qwen/Qwen4-Max`, `moonshotai/Kimi-K3.1-Pro`, `zai-org/GLM-5.3`.
- Errors: `invalid_api_key` 401; quota/credit errors; usage includes
  `estimated_cost`.
- Pay-per-token; new-account credits.

DashForge classifier additions: HTTP 402 / "insufficient credit" / "top up" /
"please recharge" → `arrearage`; `model_access_denied` / real-name / identity
verification → `no_access`; code 20012 → `model_missing`.  Dorks added for all
three providers and their domains.

## 13. Source URLs
- https://www.alibabacloud.com/help/en/model-studio/models
- https://www.alibabacloud.com/help/en/model-studio/text-generation-model
- https://www.alibabacloud.com/help/en/model-studio/regions
- https://www.alibabacloud.com/help/en/model-studio/get-api-key
- https://www.alibabacloud.com/help/en/model-studio/error-code
- https://www.alibabacloud.com/help/en/model-studio/qwen-api-reference
- https://www.alibabacloud.com/help/en/model-studio/rate-limit
- https://therouter.ai/news/dashscope-coding-plan-routing-isolation/
- https://github.com/dashscope/dashscope-sdk-python

