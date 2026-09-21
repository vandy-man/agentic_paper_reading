import json
import os
import re
import time
from pathlib import Path

from app.config import settings

SUMMARIZE_SYSTEM = (
    "你是一位学术论文分析助手。你只输出一个合法的 JSON 对象（不要 markdown 代码块、不要多余文字），"
    "字段全部使用简体中文。"
)

SUMMARIZE_PROMPT = """关注方向：{directions}

论文标题：{title}

摘要：
{abstract}

请输出如下 JSON：
{{
  "title_zh": "论文标题的中文翻译",
  "summary_zh": "2-3句话的中文摘要：做了什么、用什么方法、效果/结论如何",
  "innovations": ["创新点1（一句话）", "创新点2", "创新点3（最多3条，可少于3条）"],
  "relevance_note": "一句话说明这篇论文与上述关注方向的关系"
}}"""

HIGHLIGHTS_SYSTEM = (
    "你是一位资深科研选题顾问。你只输出一个合法的 JSON 对象（不要 markdown 代码块、不要多余文字），"
    "内容使用简体中文。"
)

HIGHLIGHTS_PROMPT = """用户关注的科研方向：{directions}

以下是候选论文列表（按相关度初筛排序）：
{items}

请从中挑选 3-5 篇最值得用户优先阅读的论文（优先：与方向高度相关、有实质性创新、影响力潜力大），
输出如下 JSON：
{{
  "highlights": [
    {{"idx": <论文序号>, "reason": "一句话推荐理由"}}
  ]
}}"""

ADJUDICATE_SYSTEM = (
    "你是一位科研文献筛选助手。你只输出一个合法的 JSON 对象（不要 markdown 代码块、不要多余文字），"
    "理由使用简体中文。"
)

ADJUDICATE_PROMPT = """用户关注的研究方向：{directions}

以下论文按关键词规则评分未达阈值，但所在类目与方向匹配（规则评分对标题不含领域词的论文不公平）。
请根据标题和摘要逐篇判断：论文核心内容是否属于上述研究方向的应用或方法研究。

{items}

输出 JSON（对每一篇都要给出判定）：
{{
  "judgments": [
    {{"idx": <序号>, "relevant": true 或 false, "reason": "一句话理由"}}
  ]
}}"""

EXPAND_SYSTEM = (
    "你是一位学术检索专家，擅长为科研方向设计数据库检索词。你只输出一个合法的 JSON 对象"
    "（不要 markdown 代码块、不要多余文字）。"
)

EXPAND_PROMPT = """研究方向：{name}

方向描述：{description}

已有检索关键词：{keywords}

请生成最多 {n} 个补充检索关键词（英文短语，每个 1-4 个单词），用于 arXiv/OpenAlex 检索，
覆盖：同义说法、词序/单复数变体、相邻术语、常见缩写。要求具体、区分度高，避免过于宽泛的单词
（如单独的 agent、model）。不要与已有关键词重复（忽略大小写）。
输出 JSON：{{"terms": ["phrase one", "phrase two", ...]}}"""

WEIXIN_QUERIES_SYSTEM = (
    "你是微信公众号内容运营专家，熟悉公众号文章标题的常用热词表达。你只输出一个合法的 JSON 对象"
    "（不要 markdown 代码块、不要多余文字）。"
)

WEIXIN_QUERIES_PROMPT = """研究方向：{name}

方向描述：{description}

学术关键词：{keywords}

请生成最多 {n} 个用于搜狗微信搜索的检索词，目标是命中公众号最近 1-2 天发布的文章。要求：
- 用公众号作者标题里的口语化/热词表达，不要学术术语的直译
- 优先组合当下热门词（如 AI、大模型、智能体、Agent、DeepSeek 等适用者），热点词+领域词的组合效果好
- 每个检索词 2-4 个词，中文为主，可含少量英文
- 多样化：覆盖方向的不同侧面，不要互相只有一字之差
输出 JSON：{{"queries": ["热词组合一", "热词组合二", ...]}}"""

DRAFT_SYSTEM = (
    "你是一位学术检索规划专家。你只输出一个合法的 JSON 对象（不要 markdown 代码块、不要多余文字）。"
)

DRAFT_PROMPT = """用户对一个论文订阅方向的自然语言描述：
{description}

请据此规划学术检索方案：
1. keywords：8-15 个英文检索短语（每个 1-4 词），覆盖核心概念、同义说法与变体，具体、区分度高
2. categories：arXiv 分类（形如 cs.IR），按相关度从高到低排列，最多 5 个，只允许 cs./stat./math./eess./q-bio./q-fin. 开头的标准 arXiv 分类
3. topic_names：2-4 个 OpenAlex 主题名称（英文，尽量用 OpenAlex 主题体系的规范名，如 "Recommender Systems and Techniques"、"Information Retrieval and Search Behavior"）

输出 JSON：{{"keywords": [...], "categories": [...], "topic_names": [...]}}"""

RESEARCH_QUERIES_SYSTEM = (
    "你是一位学术检索专家。你只输出一个合法的 JSON 对象（不要 markdown 代码块、不要多余文字）。"
)

RESEARCH_QUERIES_PROMPT = """用户在精读论文时提出了一个想深入调研的问题：

{question}

（问题来源论文标题，供理解语境：{title}）

请把这个问题转化为 3-6 个英文检索短语（每个 1-5 词），用于在 arXiv / OpenAlex 检索相关文献：
覆盖问题的核心概念、关键方法名、同义说法。要求具体、区分度高，避免过于宽泛的单词。
输出 JSON：{{"queries": ["phrase one", "phrase two", ...]}}"""

RESEARCH_SYNTH_SYSTEM = (
    "你是一位学术调研助手，擅长把一批文献快速消化成面向问题的中文简报。"
    "你只输出一个合法的 JSON 对象（不要 markdown 代码块、不要多余文字）。输出为简体中文纯文本，不要 Markdown 标记。"
)

RESEARCH_SYNTH_PROMPT = """调研问题：{question}

检索到的相关文献（序号、标题、年份、摘要片段）：
{items}

请完成两件事：
1. brief：针对调研问题的中文简报（300-800 字），分点回答问题（用 1. 2. 3. 编号），
   每个编号点必须独占一行（编号前有换行符 \n），综合多篇文献的观点，
   在相应结论后标注来源序号（如 [1][3]）。如文献不足以回答，明确指出并给出目前能确定的部分。
2. picks：从文献中挑出最值得优先阅读的 4-8 篇，每篇一句话说明推荐理由。

输出 JSON：
{{"brief": "...", "picks": [{{"idx": 0, "reason": "一句话理由"}}, ...]}}"""

LOCATE_SYSTEM = (
    "你是一位学术论文检索助手。你只输出一个合法的 JSON 对象（不要 markdown 代码块、不要多余文字）。"
)

LOCATE_ALIGN_PROMPT = """用户在一篇论文的中文解读/摘要中选中了一段文字，想在论文英文原文中定位对应内容。
论文标题：{title}

选中内容：
{selection}

下面是论文英文原文（按页标记；论文过长时只提供了其中一个片段，找不到对应内容属正常情况）：
{paper_text}

请从上面的原文中找出与选中内容语义对应的段落，并给出最多 5 条定位引用：
- 每条引用必须从上面的原文中逐字复制（保持原词原序；不要改写、不要翻译、不要缩写、不要补全省略号）
- 每条引用 8-40 个英文单词，且必须来自同一页（不要跨页拼接）
- 优先选最能体现选中内容语义的核心句子，按相关性从高到低排列
- 引用之间的空白差异无所谓，但单词和顺序必须与原文完全一致
- 若该片段确实没有对应内容，返回空列表
输出 JSON：{{"quotes": ["verbatim sentence from the paper", ...]}}"""


NOTE_TAGS_SYSTEM = (
    "你是一位论文阅读笔记整理助手。你只输出一个合法的 JSON 对象（不要 markdown 代码块、不要多余文字）。"
    "标签使用简体中文。"
)

NOTE_TAGS_PROMPT = """以下是我的论文阅读笔记（从 AI 陪读对话中划选收藏的片段）：

{items}

已有标签词表（按使用次数排序。优先复用词表里的标签，语义相近就算匹配；只有当某条笔记确实放不进任何已有标签时才新建，新标签必须是简短通用的主题词，2-6 个字）：
{vocab}

请给每条笔记打 1-3 个标签，反映其内容主题（方法名、概念、任务领域等）；
禁止使用「笔记」「论文」「其他」这类无信息量的标签。
输出 JSON（对每条笔记都要有结果，id 必须原样返回）：
{{"results": [{{"id": <笔记id>, "tags": ["标签1", "标签2"]}}, ...]}}"""


# ---- provider 解析（参考 treasure_bowl packages/server/src/llm/factory.ts）----
# 优先级：APR_LLM_* 环境变量 > config.json provider 注册表 > 旧版 ANTHROPIC_* 环境变量兜底
_PROJECT_ROOT = Path(__file__).resolve().parents[2]
_CONFIG_PATHS = (
    _PROJECT_ROOT / "config.json",
    _PROJECT_ROOT.parent / "treasure_bowl" / "config.json",
)
_DEFAULT_MODEL_PREFERENCE = ("glm-5.2", "glm-5.1", "glm-4.5")
_ENV_SUB_RE = re.compile(r"\$\{([A-Za-z0-9_]+)\}")
# GLM 思考模型的输出可能夹带 <think> 块，先剥掉再解析 JSON（参考 treasure_bowl openai.ts）
_THINK_RE = re.compile(r"<think>.*?</think>\s*", re.IGNORECASE | re.DOTALL)
_THINK_FULL_RE = re.compile(r"<think>(.*?)</think>", re.IGNORECASE | re.DOTALL)


class _ThinkSplitter:
    """流式拆分内联 <think> 块与正文：feed(delta) 返回 [(kind, text), ...]，flush() 收尾。"""

    def __init__(self) -> None:
        self.buf = ""
        self.in_think = False

    @staticmethod
    def _split_safe(buf: str, tag: str) -> tuple[str, str]:
        # 尾部若是 tag 的前缀（标签可能被 deltas 切断），先扣住不发射
        for i in range(min(len(tag) - 1, len(buf)), 0, -1):
            if tag.startswith(buf[-i:]):
                return buf[:-i], buf[-i:]
        return buf, ""

    def feed(self, delta: str) -> list[tuple[str, str]]:
        self.buf += delta
        out: list[tuple[str, str]] = []
        while True:
            if self.in_think:
                end = self.buf.find("</think>")
                if end == -1:
                    safe, keep = self._split_safe(self.buf, "</think>")
                    if safe:
                        out.append(("thinking", safe))
                        self.buf = keep
                    break
                out.append(("thinking", self.buf[:end]))
                self.buf = self.buf[end + len("</think>") :]
                self.in_think = False
            else:
                start = self.buf.find("<think>")
                if start == -1:
                    safe, keep = self._split_safe(self.buf, "<think>")
                    if safe:
                        out.append(("content", safe))
                        self.buf = keep
                    break
                if start > 0:
                    out.append(("content", self.buf[:start]))
                self.buf = self.buf[start + len("<think>") :]
                self.in_think = True
        return out

    def flush(self) -> list[tuple[str, str]]:
        rest, self.buf = self.buf, ""
        if not rest:
            return []
        return [("thinking" if self.in_think else "content", rest)]


def _subst_env(value: str) -> str:
    return _ENV_SUB_RE.sub(lambda m: os.environ.get(m.group(1), ""), value)


def _load_providers() -> list[dict]:
    for path in _CONFIG_PATHS:
        try:
            data = json.loads(path.read_text())
            providers = data.get("providers")
            if providers:
                return providers
        except (OSError, json.JSONDecodeError, AttributeError):
            continue
    return []


def _resolve_provider() -> dict:
    """Returns {model, base_url, api_key}; registry 首选含 glm-5.2 的 provider（同 factory 默认序）。"""
    providers = _load_providers()
    if providers:
        provider = providers[0]
        for candidate in providers:
            model_ids = [m.get("id") for m in candidate.get("models", [])]
            if any(mid in _DEFAULT_MODEL_PREFERENCE for mid in model_ids):
                provider = candidate
                break
        model_ids = [m.get("id") for m in provider.get("models", [])]
        model = settings.llm_model or next(
            (mid for mid in _DEFAULT_MODEL_PREFERENCE if mid in model_ids),
            model_ids[0] if model_ids else "glm-5.2",
        )
        base_url = settings.llm_base_url or _subst_env(provider.get("baseUrl") or "")
        api_key = settings.llm_auth_token or _subst_env(provider.get("apiKey") or "")
        return {"model": model, "base_url": base_url or None, "api_key": api_key or None}
    model = settings.llm_model or os.environ.get("ANTHROPIC_DEFAULT_HAIKU_MODEL", "glm-5-turbo")
    base_url = settings.llm_base_url or os.environ.get("ANTHROPIC_BASE_URL")
    api_key = settings.llm_auth_token or os.environ.get("ANTHROPIC_AUTH_TOKEN") or os.environ.get(
        "ANTHROPIC_API_KEY"
    )
    return {"model": model, "base_url": base_url, "api_key": api_key}


def _is_anthropic_protocol(base_url: str | None) -> bool:
    lowered = (base_url or "").lower()
    return "anthropic" in lowered or "claude" in lowered


class LLM:
    def __init__(self) -> None:
        resolved = _resolve_provider()
        self.model = resolved["model"]
        self.base_url = resolved["base_url"]
        self.anthropic_protocol = _is_anthropic_protocol(self.base_url)
        self.client = None
        try:
            if self.anthropic_protocol:
                from anthropic import Anthropic

                kwargs = {"timeout": 90.0}
                if self.base_url:
                    kwargs["base_url"] = self.base_url
                if resolved["api_key"]:
                    kwargs["auth_token"] = resolved["api_key"]
                self.client = Anthropic(**kwargs)
            else:
                from openai import OpenAI

                kwargs = {"timeout": 90.0}
                if self.base_url:
                    kwargs["base_url"] = self.base_url
                if resolved["api_key"]:
                    kwargs["api_key"] = resolved["api_key"]
                self.client = OpenAI(**kwargs)
        except Exception as exc:
            print(f"[llm] client init failed: {exc}")
        protocol = "anthropic" if self.anthropic_protocol else "openai"
        print(f"[llm] provider: {self.model} @ {self.base_url} ({protocol})")

    @property
    def available(self) -> bool:
        return self.client is not None

    def _chat(self, system: str, user: str, max_tokens: int = 2000) -> str | None:
        for attempt in range(3):
            try:
                if self.anthropic_protocol:
                    resp = self.client.messages.create(
                        model=self.model,
                        max_tokens=max_tokens,
                        system=system,
                        messages=[{"role": "user", "content": user}],
                    )
                    text = "".join(
                        block.text for block in resp.content if getattr(block, "type", "") == "text"
                    )
                else:
                    resp = self.client.chat.completions.create(
                        model=self.model,
                        max_tokens=max_tokens,
                        messages=[
                            {"role": "system", "content": system},
                            {"role": "user", "content": user},
                        ],
                    )
                    text = resp.choices[0].message.content if resp.choices else ""
                return _THINK_RE.sub("", text or "").strip()
            except Exception as exc:
                print(f"[llm] attempt {attempt + 1} failed: {exc}")
                time.sleep(2 * (attempt + 1))
        return None

    def chat_history(self, system: str, messages: list[dict], max_tokens: int = 6000) -> str | None:
        """多轮对话（陪读问答）：messages 为 [{role: user|assistant, content}]，
        返回 {thinking, content}，thinking 为模型思考过程（可能为 None）。"""
        for attempt in range(3):
            try:
                reasoning = ""
                if self.anthropic_protocol:
                    msgs: list[dict] = []  # Claude 要求同角色消息合并
                    for m in messages:
                        if msgs and msgs[-1]["role"] == m["role"]:
                            msgs[-1]["content"] += "\n\n" + m["content"]
                        else:
                            msgs.append({"role": m["role"], "content": m["content"]})
                    resp = self.client.messages.create(
                        model=self.model,
                        max_tokens=max_tokens,
                        system=system,
                        messages=msgs,
                    )
                    text = "".join(
                        block.text for block in resp.content if getattr(block, "type", "") == "text"
                    )
                else:
                    resp = self.client.chat.completions.create(
                        model=self.model,
                        max_tokens=max_tokens,
                        messages=[{"role": "system", "content": system}]
                        + [{"role": m["role"], "content": m["content"]} for m in messages],
                    )
                    message = resp.choices[0].message if resp.choices else None
                    text = (message.content if message else "") or ""
                    # 部分渠道把思考放在独立字段（DeepSeek 风格）
                    reasoning = str(getattr(message, "reasoning_content", "") or "") if message else ""
                m = _THINK_FULL_RE.search(text or "")
                if m:
                    reasoning = reasoning or m.group(1).strip()
                content = _THINK_RE.sub("", text or "").strip()
                return {"thinking": reasoning.strip() or None, "content": content}
            except Exception as exc:
                print(f"[llm] chat attempt {attempt + 1} failed: {exc}")
                time.sleep(2 * (attempt + 1))
        return None

    def chat_history_stream(self, system: str, messages: list[dict], max_tokens: int = 6000):
        """多轮对话流式版：逐段 yield (kind, delta)，kind 为 "thinking" 或 "content"。"""
        try:
            if self.anthropic_protocol:
                # Anthropic 协议暂不走流式：退化为整段返回
                result = self.chat_history(system, messages, max_tokens)
                if not result:
                    return
                if result.get("thinking"):
                    yield "thinking", result["thinking"]
                if result.get("content"):
                    yield "content", result["content"]
                return
            stream = self.client.chat.completions.create(
                model=self.model,
                max_tokens=max_tokens,
                stream=True,
                messages=[{"role": "system", "content": system}]
                + [{"role": m["role"], "content": m["content"]} for m in messages],
            )
            splitter = _ThinkSplitter()
            for chunk in stream:
                if not chunk.choices:
                    continue
                delta = chunk.choices[0].delta
                reasoning = getattr(delta, "reasoning_content", None)
                if reasoning:
                    yield "thinking", str(reasoning)
                piece = getattr(delta, "content", None)
                if piece:
                    for kind, text in splitter.feed(piece):
                        yield kind, text
            for kind, text in splitter.flush():
                yield kind, text
        except Exception as exc:
            print(f"[llm] stream failed: {exc}")
            yield "error", str(exc)

    def chat_json(self, system: str, user: str, max_tokens: int = 2000) -> dict | None:
        # 解析失败（输出截断/夹带文字）时重试一次
        for _ in range(2):
            raw = self._chat(system, user, max_tokens)
            if not raw:
                return None
            cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw.strip())
            try:
                return json.loads(cleaned)
            except json.JSONDecodeError:
                m = re.search(r"\{.*\}", cleaned, re.S)
                if m:
                    try:
                        return json.loads(m.group(0))
                    except json.JSONDecodeError:
                        continue
        return None

    def summarize_paper(self, title: str, abstract: str, directions: str) -> dict | None:
        prompt = SUMMARIZE_PROMPT.format(
            directions=directions,
            title=title,
            abstract=(abstract or "(无摘要，请基于标题判断)")[:6000],
        )
        return self.chat_json(SUMMARIZE_SYSTEM, prompt)

    def pick_highlights(self, items: list[dict], directions: str) -> list[dict] | None:
        lines = "\n".join(
            f"{it['idx']}. [{it['score']}分] {it['title_zh'] or it['title']} —— {it['summary_zh'] or '(无摘要)'}"
            for it in items
        )
        result = self.chat_json(
            HIGHLIGHTS_SYSTEM, HIGHLIGHTS_PROMPT.format(directions=directions, items=lines)
        )
        if not result or not isinstance(result.get("highlights"), list):
            return None
        return result["highlights"]

    def adjudicate_relevance(self, items: list[dict], directions: str) -> list[dict] | None:
        lines = "\n".join(
            f"{it['idx']}. {it['title']}\n   摘要: {it['abstract'][:400] if it['abstract'] else '(无)'}"
            for it in items
        )
        result = self.chat_json(
            ADJUDICATE_SYSTEM, ADJUDICATE_PROMPT.format(directions=directions, items=lines),
            max_tokens=3000,
        )
        if not result or not isinstance(result.get("judgments"), list):
            return None
        return result["judgments"]

    def expand_keywords(self, name: str, keywords: list[str], n: int = 12, description: str = "") -> list[str]:
        base_lower = {k.lower() for k in keywords}
        result = self.chat_json(
            EXPAND_SYSTEM,
            EXPAND_PROMPT.format(
                name=name,
                description=description.strip() or "(无)",
                keywords=", ".join(keywords) or "(无)",
                n=n,
            ),
        )
        terms = []
        if not result or not isinstance(result.get("terms"), list):
            return []
        for t in result["terms"]:
            t = str(t).strip().lower()
            if t and t not in base_lower and t not in terms and len(t) <= 40:
                terms.append(t)
        return terms[:n]

    def weixin_queries(self, name: str, keywords: list[str], n: int = 10, description: str = "") -> list[str]:
        result = self.chat_json(
            WEIXIN_QUERIES_SYSTEM,
            WEIXIN_QUERIES_PROMPT.format(
                name=name,
                description=description.strip() or "(无)",
                keywords=", ".join(keywords) or "(无)",
                n=n,
            ),
        )
        queries = []
        for q in (result or {}).get("queries") or []:
            q = str(q).strip()
            if q and q not in queries and len(q) <= 30:
                queries.append(q)
        return queries[:n]

    def draft_search_profile(self, description: str) -> dict | None:
        """自然语言描述 → 检索方案（关键词/类目/topic 名）。topic id 由调用方经 OpenAlex API 解析。"""
        result = self.chat_json(DRAFT_SYSTEM, DRAFT_PROMPT.format(description=description.strip()))
        if not result:
            return None
        keywords = [str(k).strip() for k in result.get("keywords") or [] if str(k).strip()][:15]
        categories = [str(c).strip() for c in result.get("categories") or [] if str(c).strip()][:5]
        topic_names = [str(t).strip() for t in result.get("topic_names") or [] if str(t).strip()][:4]
        if not keywords and not categories:
            return None
        return {"keywords": keywords, "categories": categories, "topic_names": topic_names}

    def research_queries(self, question: str, title: str = "") -> list[str]:
        result = self.chat_json(
            RESEARCH_QUERIES_SYSTEM,
            RESEARCH_QUERIES_PROMPT.format(question=question.strip()[:600], title=(title or "(无)")[:200]),
        )
        queries = [
            str(q).strip()
            for q in (result.get("queries") or [])
            if str(q).strip() and len(str(q).strip()) <= 60
        ]
        return queries[:6]

    def locate_align(self, selection: str, paper_text: str, title: str = "") -> list[str]:
        # GLM 思考模型 token 上限太低会被推理耗尽导致正文为空，需给足余量
        result = self.chat_json(
            LOCATE_SYSTEM,
            LOCATE_ALIGN_PROMPT.format(
                selection=selection.strip()[:800],
                paper_text=paper_text[:120000],
                title=(title or "(无)")[:200],
            ),
            max_tokens=4000,
        )
        quotes = []
        for q in result.get("quotes") or []:
            q = re.sub(r"\s+", " ", str(q).strip())
            if 20 <= len(q) <= 400 and " " in q:
                quotes.append(q)
        return quotes[:5]

    def synthesize_research(self, question: str, items: list[dict]) -> dict | None:
        lines = "\n".join(
            f"{it['idx']}. [{it.get('year') or '未知年份'}] {it['title']}\n   摘要: {it['abstract'][:400]}"
            for it in items
        )
        return self.chat_json(
            RESEARCH_SYNTH_SYSTEM,
            RESEARCH_SYNTH_PROMPT.format(question=question.strip(), items=lines),
            max_tokens=6000,
        )

    def tag_notes(self, notes: list[dict], vocab: list[str]) -> dict | None:
        lines = "\n".join(
            f"{it['id']}. [{it.get('paper_title') or '未知论文'}] {(it['content'] or '').strip()[:160]}"
            for it in notes
        )
        return self.chat_json(
            NOTE_TAGS_SYSTEM,
            NOTE_TAGS_PROMPT.format(items=lines, vocab="、".join(vocab) or "(还没有任何标签)"),
            max_tokens=4000,
        )
