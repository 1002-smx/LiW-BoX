# Model Behavior Profiles

[中文](README.md) | [日本語](README.ja.md)

This directory holds **per-model-family behavior profiles** (JSON). The program picks the right profile automatically based on the loaded model:

```
Resolution priority:
  1. the profile given via the --config startup flag
  2. the remembered choice (switching profiles in-app with /model is remembered and reused next launch)
  3. longest match between the model file name and each profile's match_keywords
  4. default.json
```

> The remembered choice is stored in `app_config.json` in the project root (maintained automatically).
> In the app, `/model` views/switches profiles and `/model forget` clears the memory for the current model.

## Fields

```json
{
  "name": "display name of the profile",
  "description": "what this profile is for",
  "match_keywords": ["qwen3"],
  "system_role": true,              // whether the model supports the system role (models that don't, like Gemma, get it merged into the first user message)
  "n_ctx": 16384,                    // optional: override the context length (e.g. Gemma is only trained at 8192)
  "prompt_language": "en_US",        // 可选：提示词语言覆盖（界面仍按用户语言，模型收到的提示词用指定语言）

  "thinking": {
    "enabled": true,                  // whether to inject the thinking-suppression directive
    "no_think_suffix": "\n/no_think", // directive appended to user messages (only thinking-capable models understand it)
    "filter_think_tags": true         // whether to strip <think> tags from output
  },
  "decision": {
    "temperature": 0.0,               // sampling temperature for the AI's search decision call
    "max_tokens": 32                  // max output for the search decision call
  },
  "search_queries": {
    "temperature": 0.0,               // sampling temperature for the AI's query-generation call
    "max_tokens": 128                 // max output for the query-generation call
  }
}
```

## Adding a profile for a new model

**Option 1: keyword auto-match**
Copy `default.json` (or the closest existing profile), rename it after your model family (e.g. `llama.json`), and set `match_keywords` to a substring of your model's file name (e.g. `["llama-3"]`).

**Option 2: pick it at startup**
```bash
python main.py --config llama.json             # a file inside model_configs/
python main.py --config /path/to/my.json       # or a config file anywhere
```
`--config` has the highest priority and overrides file-name matching.

## How to fill in the thinking fields

- Model understands `/no_think` and puts reasoning inside `<think>...</think>` tags
  (e.g. Qwen3, DeepSeek-R1, DeepSeek-V3.1+) → `enabled: true`, `filter_think_tags: true`
- Model doesn't understand `/no_think` (e.g. Llama, Mistral, Gemma, GLM, Qwen2.5)
  → `enabled: false`, so the directive isn't fed to the model as plain text
- Model outputs reasoning but uses a different switch/tag → adjust `no_think_suffix`
  per the model's docs; `filter_think_tags` can be enabled on its own
