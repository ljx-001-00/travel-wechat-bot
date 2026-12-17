# -*- coding: utf-8 -*-
"""检索封装：复用 rag-knowledge-base 的混合检索逻辑（BM25 + 向量 + RRF）。

单份知识库文档在启动时切块并常驻内存，不做 faiss 持久化；
嵌入模型首次使用时懒加载，加载失败自动降级为纯 BM25。
EMBED_PROVIDER 支持：
- st        sentence-transformers（bge-small-zh，需要 torch）
- fastembed ONNX 版 bge-small-zh（轻量、无 torch，部署首选）
- none      纯 BM25（测试 / 降级）
"""

import logging
import os
import re
import threading
from pathlib import Path

import jieba
import numpy as np
from rank_bm25 import BM25Plus

logger = logging.getLogger(__name__)

_BASE_DIR = Path(__file__).resolve().parent

# 只过滤语气词/疑问词，保留「吃/住/玩/去」等可能有内容指向的词
_STOPWORDS = {
    "的", "了", "吗", "呢", "啊", "吧", "呀", "嘛", "么", "哦", "嗯",
    "是", "在", "有", "和", "与", "及", "或", "也", "都", "就", "很", "太",
    "我", "你", "他", "她", "它", "我们", "你们", "他们", "一下", "一个",
    "请问", "请", "帮", "想", "要", "去", "来", "还", "能", "可以",
    "什么", "怎么", "怎么样", "如何", "哪里", "哪儿", "哪个", "哪家", "哪些",
    "多少", "是不是", "告诉", "知道", "推荐", "比较", "大概", "附近", "还有",
    "游", "玩",
}
_PUNCT_RE = re.compile(r"^[\s\W_]+$", re.UNICODE)
_HEADING_RE = re.compile(r"^(#{2,3})\s*(.+?)\s*$")

# 相关性门槛：关键词覆盖率 / 向量相似度
# 阈值复查结论（M1-LAT）：覆盖率门槛**维持 0.4 不降**。
# - 美食段被漏召不是门槛问题（「桂林有什么好吃的」对美食段覆盖率 0.5 本已过线），
#   而是同分段落排序把它挤出了 top_k，靠下面的意图→章节加权解决；
# - 行程子块被误杀是因为「两天」和标题里的「2 日」写法不一致（覆盖率 1/3=0.33），
#   靠 _normalize_day_terms 归一化天数写法解决；
# - 试过降到 0.3，结果「明天北京天气怎么样」只命中行程说明里的「天气」就过线（1/3=0.33），
#   会硬凑答案，所以不降门槛。
_MIN_COVERAGE = 0.4
_MIN_VECTOR_SCORE = 0.45

# 天数写法归一化：两天 / 2 天 / 2 日 / 三日游 / 2 天游 → 2日 / 3日，
# 让「三天怎么玩」「成都三日游」能匹配「2 日」模板标题与「第 N 天」行程段
_CN_NUM_MAP = {"一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5,
               "六": 6, "七": 7, "八": 8, "九": 9, "十": 10}
_DAY_TERM_RE = re.compile(r"(\d+|[一二两三四五六七八九十])\s*(?:天|日)游?")


def _normalize_day_terms(text):
    """把「N 天 / N 日 / N 日游 / N 天游」统一成「N日」，查询与分段同一规则。"""
    def _repl(match):
        raw = match.group(1)
        num = raw if raw.isdigit() else str(_CN_NUM_MAP.get(raw, ""))
        return (num + "日") if num else match.group(0)
    return _DAY_TERM_RE.sub(_repl, str(text or ""))


# 实时天气不在知识库范围：问「天气/气温/下雨…」直接返回空走兜底，
# 防止「天气」二字在季节/贴士段落里误命中被当成攻略回答
_WEATHER_RE = re.compile(r"(天气|气温|下雨|降雨|降雪|下雪|冷不冷|热不热|晴天|阴天|台风|weather|天気|날씨)", re.I)

# 意图 → 章节加权：命中对应章节的段落在 RRF 分数上乘加权系数，优先进入 top_k。
# 例：intent=food 时「美食」段优先；intent=itinerary 时「行程模板/行程参考」段优先。
_SECTION_BOOST = 2.5
_INTENT_SECTION_KEYWORDS = {
    "food": ("美食",),
    "itinerary": ("行程",),
}

# 城市限定加权：问题里点名了某城市时，该城市的段落在 RRF 分数上再乘系数，
# 避免 200 城混检时同为「美食/交通」段的其它城市把目标城市挤下去。
_CITY_BOOST = 2.5

# 切块结果按（目录 + 文件列表签名）缓存：测试/多实例重复创建 RagService 时不用反复分词
_CHUNK_CACHE = {}


def _infer_file_city(text):
    """从 Markdown 第一个一级标题推断城市名（如「# 杭州 HANGZHOU」→ 杭州）。"""
    for line in str(text or "").splitlines():
        s = line.strip()
        if s.startswith("# "):
            m = re.match(r"#\s*([\u4e00-\u9fff]{2,8})", s)
            if m:
                return re.sub(r"(旅游)?知识库$", "", m.group(1))
            break
    return ""


def _chunk_city(section, file_city):
    """段落所属城市：优先取「城市 · 小节」前缀，否则用文件级城市。"""
    if " · " in (section or ""):
        return section.split(" · ", 1)[0].strip()
    return file_city


def _tokenize(text):
    """jieba 分词并过滤标点/停用词，用于 BM25 与关键词覆盖率（天数写法先归一化）。"""
    tokens = []
    for w in jieba.lcut(_normalize_day_terms(text)):
        w = w.strip().lower()
        if not w or _PUNCT_RE.match(w) or w in _STOPWORDS:
            continue
        tokens.append(w)
    return tokens


def _split_markdown(text, source, max_chars=300):
    """按 ## / ### 小节切块，块内按空行分段，相邻小段合并到 max_chars 以内。"""
    blocks = []
    top_section = ""
    section = ""
    buf = []

    def flush():
        para = "\n".join(x for x in buf if x.strip()).strip()
        buf.clear()
        if para:
            blocks.append((top_section, section, para))

    for line in text.splitlines():
        m = _HEADING_RE.match(line.strip())
        if m:
            flush()
            title = m.group(2)
            if m.group(1) == "##":
                top_section = title
                section = title
            else:
                section = "%s / %s" % (top_section, title) if top_section else title
            continue
        if not line.strip():
            flush()
            continue
        buf.append(line.strip())
    flush()

    chunks = []
    for top, sec, para in blocks:
        prefix = "【%s】" % sec if sec else ""
        if (chunks and chunks[-1]["section"] == sec and chunks[-1]["top_section"] == top
                and len(chunks[-1]["text"]) + len(para) <= max_chars):
            chunks[-1]["text"] += "\n" + para
            chunks[-1]["tokens"] = _tokenize(chunks[-1]["text"])
        else:
            text_full = prefix + para
            chunks.append({
                "source": source,
                "top_section": top,
                "section": sec,
                "text": text_full,
                "tokens": _tokenize(text_full),
            })
    return chunks


def _rrf_fuse(vector_hits, bm25_hits, k=60):
    """RRF 融合：score = sum(1 / (k + rank))，按 chunk 下标合并两路结果。"""
    fused = {}
    for rank, hit in enumerate(vector_hits, start=1):
        entry = fused.setdefault(hit["idx"], {"idx": hit["idx"], "rrf_score": 0.0})
        entry["rrf_score"] += 1.0 / (k + rank)
        entry["vector_score"] = max(entry.get("vector_score", 0.0), hit["vector_score"])
    for rank, hit in enumerate(bm25_hits, start=1):
        entry = fused.setdefault(hit["idx"], {"idx": hit["idx"], "rrf_score": 0.0})
        entry["rrf_score"] += 1.0 / (k + rank)
        entry["bm25_score"] = max(entry.get("bm25_score", 0.0), hit["bm25_score"])
    return sorted(fused.values(), key=lambda x: x["rrf_score"], reverse=True)


def _coverage(q_tokens, chunk_tokens):
    """关键词覆盖率：问题词有多少比例出现在段落里（防无关问题硬凑答案）。"""
    if not q_tokens:
        return 0.0
    unique_q = set(q_tokens)
    pool = set(chunk_tokens)
    hit = sum(1 for t in unique_q if t in pool)
    return hit / len(unique_q)


class _OnnxReranker:
    """ONNX 交叉编码器重排（参考 rag-knowledge-base 的 reranker_onnx.py）。"""

    def __init__(self, model_dir, tokenizer_cls):
        import onnxruntime as ort
        model_path = os.path.join(model_dir, "model.onnx")
        if not os.path.isfile(model_path):
            raise FileNotFoundError(model_path)
        self.session = ort.InferenceSession(model_path, providers=["CPUExecutionProvider"])
        self.tokenizer = tokenizer_cls.from_pretrained(model_dir)
        self.input_names = {i.name for i in self.session.get_inputs()}

    def rerank(self, query, hits, top_k):
        """对候选段落按 (query, doc) 得分重排，返回 top_k。"""
        pairs = [[query, h["text"]] for h in hits]
        enc = self.tokenizer(pairs, padding=True, truncation=True, max_length=512, return_tensors="np")
        feeds = {k: v for k, v in enc.items() if k in self.input_names}
        logits = self.session.run(None, feeds)[0]
        scores = [float(x[-1]) for x in logits]
        order = sorted(range(len(hits)), key=lambda i: scores[i], reverse=True)[:top_k]
        out = []
        for i in order:
            item = dict(hits[i])
            item["rerank_score"] = scores[i]
            out.append(item)
        return out


class RagService:
    """知识库检索服务：启动时切块建 BM25，向量索引按需懒加载。"""

    def __init__(self, knowledge_dir=None, embed_model=None, top_k=4):
        """加载 knowledge/ 下全部 *.md 并构建内存索引。"""
        self.knowledge_dir = Path(
            knowledge_dir or os.environ.get("KNOWLEDGE_DIR") or (_BASE_DIR / "knowledge")
        )
        self.embed_model_name = embed_model or os.environ.get("EMBED_MODEL", "BAAI/bge-small-zh-v1.5")
        self.provider = (os.environ.get("EMBED_PROVIDER", "st") or "st").strip().lower()
        self.top_k = int(top_k)
        self.use_reranker = os.environ.get("USE_RERANKER", "0").strip() == "1"
        self._lock = threading.Lock()
        self._search_lock = threading.Lock()
        self.chunks = self._load_chunks()
        self._city_names = sorted(
            {c.get("city", "") for c in self.chunks if c.get("city")},
            key=len, reverse=True,
        )
        self._bm25 = BM25Plus([c["tokens"] for c in self.chunks]) if self.chunks else None
        self._embedder = None
        self._chunk_vecs = None
        self._embed_failed = False
        self._reranker = None
        self._reranker_ready = False

    @property
    def kb_chunks(self):
        """知识库切块数量（/health 用）。"""
        return len(self.chunks)

    def _load_chunks(self):
        """读取知识库目录下全部 markdown 并切块（同目录同文件签名命中内存缓存）。"""
        chunks = []
        if not self.knowledge_dir.is_dir():
            logger.warning("知识库目录不存在: %s", self.knowledge_dir)
            return chunks
        files = sorted(self.knowledge_dir.glob("*.md"))
        signature = (
            str(self.knowledge_dir.resolve()),
            tuple((p.name, p.stat().st_size, p.stat().st_mtime_ns) for p in files),
        )
        cached = _CHUNK_CACHE.get(signature)
        if cached is not None:
            return cached
        for path in files:
            try:
                text = path.read_text(encoding="utf-8")
            except Exception as exc:  # noqa: BLE001
                logger.warning("读取知识库文件失败 %s: %s", path, exc)
                continue
            file_city = _infer_file_city(text)
            for chunk in _split_markdown(text, path.name):
                chunk["city"] = _chunk_city(chunk.get("section", ""), file_city)
                chunks.append(chunk)
        _CHUNK_CACHE[signature] = chunks
        return chunks

    def _load_embedder(self):
        """按 EMBED_PROVIDER 加载嵌入模型，返回 (类型, 模型对象)。"""
        if self.provider == "fastembed":
            from fastembed import TextEmbedding
            return "fastembed", TextEmbedding(model_name=self.embed_model_name)
        from sentence_transformers import SentenceTransformer
        return "st", SentenceTransformer(self.embed_model_name)

    def _encode(self, texts):
        """把文本编码成归一化向量矩阵（适配 sentence-transformers 与 fastembed 两种接口）。"""
        if getattr(self, "_embed_kind", "") == "fastembed":
            arr = np.asarray(list(self._embedder.embed(texts)), dtype="float32")
            if arr.ndim == 1:
                arr = arr.reshape(1, -1)
            norms = np.linalg.norm(arr, axis=1, keepdims=True)
            norms[norms == 0] = 1.0
            return arr / norms
        vecs = self._embedder.encode(texts, normalize_embeddings=True, show_progress_bar=False)
        return np.asarray(vecs, dtype="float32")

    def _ensure_index_ready(self):
        """懒加载嵌入模型并计算块向量；失败降级为纯 BM25。"""
        with self._lock:
            if self._embed_failed or self._chunk_vecs is not None:
                return self._embedder is not None and self._chunk_vecs is not None
            if self.provider not in ("st", "fastembed"):
                logger.info("EMBED_PROVIDER=%s，使用纯 BM25 检索", self.provider)
                self._embed_failed = True
                return False
            try:
                kind, model = self._load_embedder()
                self._embed_kind = kind
                self._embedder = model
                if self.chunks:
                    self._chunk_vecs = self._encode([c["text"] for c in self.chunks])
                else:
                    self._chunk_vecs = np.zeros((0, 0), dtype="float32")
                logger.info(
                    "嵌入模型已加载: %s（provider=%s，%d 块）",
                    self.embed_model_name, kind, len(self.chunks),
                )
                return True
            except Exception as exc:  # noqa: BLE001
                logger.warning("嵌入模型加载失败，降级为纯 BM25: %s", exc)
                self._embed_failed = True
                self._embedder = None
                return False

    def warm_up(self):
        """启动预热：提前加载嵌入模型并算好块向量，避免首个请求吃冷启动。"""
        self._ensure_index_ready()

    def _vector_hits(self, query):
        """向量召回（模型未就绪或出错时返回空列表）。"""
        try:
            qv = self._encode([query])[0]
            sims = np.asarray(self._chunk_vecs, dtype="float32") @ np.asarray(qv, dtype="float32")
            ranked = np.argsort(-sims)[:10]
            return [{"idx": int(i), "vector_score": float(sims[i])} for i in ranked]
        except Exception as exc:  # noqa: BLE001
            logger.warning("向量检索失败，降级为纯 BM25: %s", exc)
            return []

    def search(self, query, top_k=None, intent=None):
        """混合检索入口：返回 top_k 个相关段落；全部不相关时返回空列表。

        intent 用于章节加权（food → 美食段优先，itinerary → 行程段优先）。
        """
        top_k = int(top_k or self.top_k)
        if not self.chunks or not str(query or "").strip():
            return []
        query_text = str(query or "")
        if _WEATHER_RE.search(query_text):
            return []  # 实时天气不在知识库范围，直接走兜底
        q_tokens = _tokenize(query)
        if not q_tokens:
            return []

        mentioned_cities = {c for c in self._city_names if c in query_text}
        boost_keywords = _INTENT_SECTION_KEYWORDS.get(intent or "", ())

        bm25_hits = []
        bm25_scores = None
        if self._bm25 is not None:
            bm25_scores = self._bm25.get_scores(q_tokens)
            ranked = sorted(range(len(self.chunks)), key=lambda i: bm25_scores[i], reverse=True)[:10]
            bm25_hits = [
                {"idx": i, "bm25_score": float(bm25_scores[i])}
                for i in ranked if bm25_scores[i] > 0
            ]

        # 候选池补充：问题点名了城市 或 有目标章节意图时，把「目标城市 + 目标章节」里
        # 与问题有词重叠的段落直接拉进候选池——200 城混检时全局 top10 常漏掉目标段。
        if mentioned_cities or boost_keywords:
            seen_idx = {h["idx"] for h in bm25_hits}
            for idx, chunk in enumerate(self.chunks):
                if idx in seen_idx:
                    continue
                if mentioned_cities and chunk.get("city") not in mentioned_cities:
                    continue
                if boost_keywords:
                    hay = "%s %s" % (chunk.get("top_section", ""), chunk.get("section", ""))
                    if not any(kw in hay for kw in boost_keywords):
                        continue
                elif not mentioned_cities:
                    continue
                if _coverage(q_tokens, chunk["tokens"]) < _MIN_COVERAGE:
                    continue
                base = float(bm25_scores[idx]) if bm25_scores is not None else 0.0
                bm25_hits.append({"idx": idx, "bm25_score": max(base, 0.01)})
                seen_idx.add(idx)

        vector_hits = []
        with self._search_lock:
            if self._ensure_index_ready():
                vector_hits = self._vector_hits(query)

        fused = _rrf_fuse(vector_hits, bm25_hits, k=60)
        if not fused:
            return []

        # 相关性闸门：关键词覆盖率或向量相似度过线才算相关（阈值与理由见文件上方注释）
        relevant = []
        for item in fused:
            chunk = self.chunks[item["idx"]]
            cov = _coverage(q_tokens, chunk["tokens"])
            if cov >= _MIN_COVERAGE or item.get("vector_score", 0.0) >= _MIN_VECTOR_SCORE:
                entry = {
                    "source": chunk["source"],
                    "city": chunk.get("city", ""),
                    "top_section": chunk.get("top_section", ""),
                    "section": chunk["section"],
                    "text": chunk["text"],
                    "score": item["rrf_score"],
                    "coverage": cov,
                }
                if "vector_score" in item:
                    entry["vector_score"] = item["vector_score"]
                if "bm25_score" in item:
                    entry["bm25_score"] = item["bm25_score"]
                relevant.append(entry)
        if not relevant:
            return []

        # 点名城市时硬过滤：只保留点名城市的段落，避免 top_k 混入异地城市的美食/交通段；
        # 点名城市没有任何一段过线时返回空，走兜底（不拿别的城市硬凑答案）。
        if mentioned_cities:
            city_entries = [e for e in relevant if e.get("city") in mentioned_cities]
            if not city_entries:
                return []
            relevant = city_entries

        # 意图 → 章节加权 + 城市限定加权，命中者优先进入 top_k
        for entry in relevant:
            boost = 1.0
            section_hit = False
            if boost_keywords:
                hay = "%s %s" % (entry.get("top_section", ""), entry.get("section", ""))
                if any(kw in hay for kw in boost_keywords):
                    boost *= _SECTION_BOOST
                    section_hit = True
            if mentioned_cities and entry.get("city") in mentioned_cities:
                boost *= _CITY_BOOST
            entry["boost"] = boost
            entry["section_hit"] = section_hit
            entry["score"] = entry["score"] * boost
        # 目标章节的段落永远排在非目标章节前面，再按加权分排序
        relevant.sort(key=lambda e: (1 if e.get("section_hit") else 0, e["score"]), reverse=True)

        if self.use_reranker:
            reranked = self._maybe_rerank(query, relevant, top_k)
            if reranked is not None:
                return reranked
        return relevant[:top_k]

    def get_itinerary_template(self, days, hint_text=""):
        """查找与天数匹配的行程模板段落（毫秒级直答骨架用），没有返回 None。

        匹配标题里带「N 日」且位于「行程」章节下的段落，如「行程模板 / 2 日（桂林+阳朔）」；
        hint_text 用来校验城市是否对得上，避免把桂林模板套给别的城市。
        """
        day_re = re.compile(r"(\d+)\s*日")
        candidates = []
        for chunk in self.chunks:
            hay = "%s %s" % (chunk.get("top_section", ""), chunk.get("section", ""))
            if "行程" not in hay:
                continue
            m = day_re.search(chunk.get("section", "")) or day_re.search(hay)
            if not m or int(m.group(1)) != int(days):
                continue
            candidates.append(chunk)
        if not candidates:
            return None
        if hint_text:
            for chunk in candidates:
                section = chunk.get("section", "")
                runs = [
                    r for r in re.findall(r"[\u4e00-\u9fff]{2,}", section)
                    if r not in ("行程模板", "行程参考")
                ]
                heads = {r[:2] for r in runs}
                if any(h in hint_text for h in heads):
                    return chunk
            return None
        return candidates[0] if len(candidates) == 1 else None

    def _maybe_rerank(self, query, hits, top_k):
        """可选重排（USE_RERANKER=1 才懒加载；缺依赖/模型时自动跳过）。"""
        if not self._reranker_ready:
            self._reranker_ready = True
            try:
                from transformers import AutoTokenizer
                model_dir = os.environ.get("RERANKER_DIR", str(_BASE_DIR / "models" / "reranker"))
                self._reranker = _OnnxReranker(model_dir, AutoTokenizer)
            except Exception as exc:  # noqa: BLE001
                logger.warning("重排器不可用，跳过重排: %s", exc)
                self._reranker = None
        if self._reranker is None:
            return None
        try:
            return self._reranker.rerank(query, hits, top_k)
        except Exception as exc:  # noqa: BLE001
            logger.warning("重排失败，沿用原排序: %s", exc)
            return None
