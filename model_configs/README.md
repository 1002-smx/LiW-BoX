# 模型行为配置说明

[English](README.en.md) | [日本語](README.ja.md)

本目录存放**每个模型系列的执行行为配置**（JSON）。程序根据当前加载的模型自动选择配置：

```
解析优先级：
  1. 启动参数 --config 指定的配置文件
  2. 配置记忆（在软件内用 /model 切换过会记住，下次启动自动使用）
  3. 模型文件名与各配置的 match_keywords 匹配（最长关键字优先）
  4. default.json
```

> 配置记忆存放在项目根目录的 `app_config.json`（程序自动维护）。
> 软件内输入 `/model` 查看/切换配置，`/model forget` 清除当前模型的记忆。

## 配置字段

```json
{
  "name": "配置显示名",
  "description": "配置用途说明",
  "match_keywords": ["qwen3"],
  "system_role": true,              // 模型是否支持 system 角色（不支持如 Gemma 会自动并入首条用户消息）
  "n_ctx": 16384,                    // 可选：覆盖上下文长度（如 Gemma 训练上下文只有 8192）
  "prompt_language": "en_US",        // 可选：提示词语言覆盖（界面仍按用户语言，模型收到的提示词用指定语言）

  "thinking": {
    "enabled": true,                // 是否注入思考抑制指令
    "no_think_suffix": "\n/no_think", // 追加到用户消息末尾的指令（仅思考型模型识别）
    "filter_think_tags": true        // 是否过滤输出中的 <think> 思考标签
  },
  "decision": {
    "temperature": 0.0,             // AI 搜索决策调用的采样温度
    "max_tokens": 32                // AI 搜索决策调用的最大输出
  },
  "search_queries": {
    "temperature": 0.0,             // AI 搜索词生成调用的采样温度
    "max_tokens": 128               // AI 搜索词生成调用的最大输出
  }
}
```

## 怎么为新模型建立配置

**方式一：修改关键字自动匹配**
复制 `default.json` 或最接近的现有配置，改名为你的模型系列（如 `llama.json`），
把 `match_keywords` 改成你模型文件名里包含的关键字（如 `["llama-3"]`）。

**方式二：启动时手动指定**
```bash
python main.py --config llama.json        # 用 model_configs/ 里的文件
python main.py --config /路径/我的配置.json  # 或用任意路径的配置文件
```
`--config` 优先级最高，会覆盖文件名匹配结果。

## 判断 thinking 字段怎么填

- 模型支持 `/no_think` 指令且思考内容在 `<think>...</think>` 标签中
  （如 Qwen3、DeepSeek-R1、DeepSeek-V3.1+）→ `enabled: true`、`filter_think_tags: true`
- 模型不认识 `/no_think`（如 Llama、Mistral、Gemma、GLM、Qwen2.5）
  → `enabled: false`，避免把指令当普通文本喂给模型
- 模型会输出思考但用的是别的开关/标签 → 按模型文档调整
  `no_think_suffix`，`filter_think_tags` 可单独开启
