from app.models import Direction, FetchedPaper

TITLE_HIT = 15
ABSTRACT_HIT = 5
KEYWORD_CAP = 80
CATEGORY_BONUS = 20
# 搜索驱动来源（按关键词全文检索命中）的基础分：中文文章标题/摘要难以命中英文关键词，
# 命中检索词只记 5 分会被阈值直接刷掉；补到 20 分送 AI 复判把关相关性
SOURCE_BONUS = {"weixin": 15}


def is_search_driven(source: str) -> bool:
    """搜索驱动来源（按词全文检索命中，无类目/元数据可依）。"""
    return source in SOURCE_BONUS


def score_paper(
    paper: FetchedPaper, directions: list[Direction]
) -> tuple[str, int, list[str], list[str]] | None:
    """Return (direction_name, score, matched_keywords, matched_categories) for the best direction."""
    title = paper.title.lower()
    abstract = (paper.abstract or "").lower()
    search_terms = " ".join(paper.search_terms).lower()
    best: tuple[str, int, list[str], list[str]] | None = None

    for direction in directions:
        kw_score = 0
        matched_keywords: list[str] = []
        for kw in direction.keywords:
            kw_l = kw.strip().lower()
            if not kw_l:
                continue
            if kw_l in title:
                kw_score += TITLE_HIT
                matched_keywords.append(kw)
            elif kw_l in abstract or kw_l in search_terms:
                # search_terms：文章是按这个词检索到的，命中本身即相关性证据
                kw_score += ABSTRACT_HIT
                matched_keywords.append(kw)
        kw_score = min(kw_score, KEYWORD_CAP)

        # 类目匹配 = arXiv 分类 + OpenAlex topic id（topic 拉取的论文由抓取器在 categories 里附上命中的 topic id）
        cat_pool = list(direction.categories) + list(direction.openalex_topics)
        matched_categories: list[str] = [c for c in cat_pool if c in paper.categories]
        if matched_categories:
            # keyword-less directions rely on categories alone, so they must clear the threshold
            cat_score = CATEGORY_BONUS if direction.keywords else 50
        else:
            cat_score = 0

        score = kw_score + cat_score + SOURCE_BONUS.get(paper.source, 0)
        if score <= 0:
            continue
        if best is None or score > best[1]:
            best = (direction.name, score, matched_keywords, matched_categories)

    return best
