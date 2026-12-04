#!/usr/bin/env python3
"""
LlamaIndex-Based RAG System
---------------------------
Retrieval-augmented answering for the library kiosk:

  question
    -> hybrid search (vector + BM25, reciprocal-rank fusion) for ~15 candidates
    -> cross-encoder reranker keeps the best few above a relevance cutoff
       (none left = "ask a librarian" reply, without calling the LLM)
    -> hours questions always get the hours page; "which databases" questions
       get the A-Z overview
    -> local LLM (Ollama) writes a short, cited answer, streamed to the kiosk

Every stage is configured from .env (see the Configuration block below), so
the same code serves the old index and the rebuilt one, and evaluation
(eval/eval_rag.py) can switch settings without code changes.

The public interface (process_query / stream_query returning FinalResult) is
shared by the web kiosk (app.py) and the desktop kiosk.

@author: Tim Bowman / Claude
@purpose: Library assistant RAG system (library details from institution.json)
"""

import asyncio
import logging
import re
import traceback
import time
from datetime import datetime
from typing import Dict, Iterator, List, Optional
from dataclasses import dataclass, field
from pathlib import Path
import os
from dotenv import load_dotenv

import lancedb as _lancedb

from llama_index.core import VectorStoreIndex, StorageContext, Settings
from llama_index.core.base.response.schema import Response
from llama_index.core.schema import TextNode, NodeWithScore, QueryBundle, MetadataMode
from llama_index.core.node_parser import SentenceSplitter
from llama_index.core.retrievers import QueryFusionRetriever
from llama_index.core.response_synthesizers import get_response_synthesizer
from llama_index.core.prompts import PromptTemplate
from llama_index.llms.ollama import Ollama
from llama_index.embeddings.ollama import OllamaEmbedding
from llama_index.vector_stores.lancedb import LanceDBVectorStore
from llama_index.retrievers.bm25 import BM25Retriever

from db_utils import DatabaseManager
from institution import INSTITUTION

# Load environment variables
load_dotenv()

# Configure logging
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s'
)
logger = logging.getLogger('LlamaIndexRAG')


def _env_bool(name: str, default: str) -> bool:
    """Read a true/false setting from the environment ("1", "true" or "yes" count as true)."""
    return os.getenv(name, default).lower() in ('1', 'true', 'yes')


# ---------------------------------------------------------------- Configuration
# Every setting below comes from .env; the defaults reproduce the original
# (Feb 2026) behaviour, so a missing setting never silently changes the kiosk.
# The live values and the evaluation that chose them are described at the top
# of ARCHITECTURE.md.
LLAMAINDEX_LLM = os.getenv('LLAMAINDEX_LLM', 'llama3.2:latest')
EMBEDDING_MODEL = os.getenv('EMBEDDING_MODEL', 'nomic-embed-text')
# Task labels some embedding models require, e.g. nomic-embed-text:
#   EMBED_QUERY_PREFIX="search_query:"  EMBED_DOC_PREFIX="search_document:"
# or EmbeddingGemma: "task: search result | query:" / "title: none | text:".
# The document label must match the one used when the index was built (build_index.py
# records it in the index's BUILD_INFO.json).
EMBED_QUERY_PREFIX = os.getenv('EMBED_QUERY_PREFIX', '')
EMBED_DOC_PREFIX = os.getenv('EMBED_DOC_PREFIX', '')
LANCEDB_STORAGE_PATH = os.getenv('LANCEDB_STORAGE_PATH', './lancedb_v2/egemma')
TABLE_NAME = os.getenv('LANCEDB_TABLE', 'library_resources')
CHUNK_SIZE = int(os.getenv('CHUNK_SIZE', '512'))
CHUNK_OVERLAP = int(os.getenv('CHUNK_OVERLAP', '50'))
# Candidates each retriever (vector, BM25) returns, and how many survive fusion
CANDIDATE_TOP_K = int(os.getenv('CANDIDATE_TOP_K', '10'))
TOP_K_RETRIEVAL = int(os.getenv('TOP_K_RETRIEVAL', '5'))
# 1 = search with the question as asked; >1 adds LLM-written rephrasings (one extra LLM call)
NUM_QUERY_VARIATIONS = int(os.getenv('NUM_QUERY_VARIATIONS', '3'))
# Cross-encoder reranker (sentence-transformers model name); empty = no reranking
RERANKER_MODEL = os.getenv('RERANKER_MODEL', '')
RERANK_TOP_N = int(os.getenv('RERANK_TOP_N', '3'))
RERANK_MIN_SCORE = float(os.getenv('RERANK_MIN_SCORE', '0.0'))
# Always include the hours page for hours questions and the A-Z overview for
# "what databases do you have?" questions (see retrieve())
HOURS_ROUTING = _env_bool('HOURS_ROUTING', 'false')
OLLAMA_HOST = os.getenv('OLLAMA_HOST', 'localhost')
OLLAMA_PORT = os.getenv('OLLAMA_PORT', '11434')
OLLAMA_KEEP_ALIVE = float(os.getenv('OLLAMA_KEEP_ALIVE', '-1'))  # seconds; -1 = never unload
LLM_CONTEXT_WINDOW = int(os.getenv('LLM_CONTEXT_WINDOW', '8192'))
LLM_THINKING = _env_bool('LLM_THINKING', 'false')

# Only these metadata fields are shown to the LLM alongside each chunk; the rest
# (chunk_index, crawl_time, source_domain, ...) is bookkeeping that wastes prompt
# tokens and that some models copy into citations like "[chunk_index: 8]".
LLM_METADATA_KEYS = ('title', 'url')

# Questions about opening hours: "hours", "open", "closing", "what time ...".
# Deliberately does not match "today" alone, so "weather today" isn't routed to hours.
HOURS_INTENT = re.compile(r"\b(hours?|open(s|ing)?|clos(e|es|ed|ing)|what time)\b", re.I)
# "What databases do you have?", "list of databases", "how many databases..."
# (but not "psychology databases", which search answers better on its own)
DB_LIST_INTENT = re.compile(r"\b(list|how many|which|what|a-z|all)\b.*\bdatabases\b|\bdatabases\b.*\b(available|access|list)\b",
                            re.I)
# Words dropped from a database's name before checking whether the question names it
_DB_NAME_NOISE = re.compile(r"\b(databases?|online|the|collection|library)\b|\(.*?\)", re.I)


def _database_name(node) -> str:
    """'NoveList Plus — Library Database' -> 'novelist plus' (for name matching)."""
    title = str(node.metadata.get('title', '')).split(' — ')[0]
    return re.sub(r"\s+", " ", _DB_NAME_NOISE.sub(" ", title)).strip().lower()


# Shown when no library text passes the reranker's relevance cutoff (off-topic or
# unanswerable questions): how to reach a librarian, from institution.json.
NO_INFO_ANSWER = INSTITUTION.no_info_answer['en']

# Answer prompt. {today} is filled in per question (date and time, so "is the library
# open now?" can be answered); {context_str} and {query_str} are filled by LlamaIndex.
# Rule 3 keeps citations to one line (Gemma otherwise cites after every sentence);
# rule 5 keeps answers kiosk-length, which also makes them faster.
QA_PROMPT = (
    f"You are a helpful library assistant at {INSTITUTION.full_name}.\n"
    "Today is {today}.\n\n"
    "Answer questions using ONLY the provided context from library documents. "
    "If information is not in the context, say so directly and politely. "
    "Never make assumptions or use external knowledge.\n\n"
    "Context information:\n"
    "---------------------\n"
    "{context_str}\n"
    "---------------------\n\n"
    "Question: {query_str}\n\n"
    "Instructions:\n"
    "1. Answer ONLY the original question\n"
    "2. Use ONLY information from the provided context\n"
    "3. End the answer with one line listing the URL of each source you used, once each, "
    f"e.g. \"Source: {INSTITUTION.example_source_url}\". Do not repeat sources after "
    "every sentence, and do not cite chunk numbers or other internal labels. If you have no "
    "answer, list no source.\n"
    "4. Always share whatever relevant information IS in the context, even if incomplete. "
    "Only say \"I don't have that information in the library resources.\" when the context "
    "contains truly nothing relevant to the question. Context about a different topic does "
    "not count as relevant: for example, 3D-printing steps do not answer a question about "
    "printing documents.\n"
    "5. Keep it short: people are reading this standing at a kiosk. Use 2 to 4 sentences, or "
    "up to 7 short bullet points when listing steps, hours or options. Leave out details "
    "the question did not ask about, but always give hours, times, dates and contact "
    "details exactly as they appear in the context.\n"
    "6. If the question asks what databases or resources are available, list any specific "
    f"databases that appear in the context and add that the complete list of {INSTITUTION.database_count} databases "
    f"is at {INSTITUTION.databases_url}\n"
    "7. For questions about opening hours, use today's date to pick the right day.\n\n"
    "Answer:"
)

# ------------------------------------------------------------------ Spanish
# Spanish questions are answered from the same English library content:
#   Spanish question -> translated to English by the LLM (translate_to_english)
#   -> the normal English search, reranker cutoff and hours/database routing
#   -> the answer prompt below, which writes the answer in Spanish.
# Searching in English keeps everything tuned on the English test set working
# (the reranker and BM25 are English-only). Measured with
#   python eval/eval_rag.py --name es-... --set eval/eval_set_es.jsonl --lang es
LANGUAGES = ('en', 'es')

# Spanish "ask a librarian" reply (institution.json); the English one if none is given
NO_INFO_ANSWER_ES = INSTITUTION.no_info_answer.get('es', NO_INFO_ANSWER)

# Kept short: it runs before every Spanish search, so it adds to the wait.
TRANSLATE_PROMPT = (
    "Translate this question, asked at a university library kiosk, into English. "
    "Keep names of databases, newspapers, websites, people and products exactly as written "
    "(for example ProQuest, JSTOR, I-Share, New York Times). "
    "If the question is already in English, repeat it unchanged. "
    "Reply with only the English question, nothing else.\n\n"
    "Question: {query}\n"
    "English:"
)

# The English prompt plus one rule. Instructions stay in English because the
# small model follows English instructions more reliably.
QA_PROMPT_ES = QA_PROMPT.replace(
    "\n\nAnswer:",
    "\n8. The question was asked in Spanish (an English translation follows it in brackets). "
    "Write the whole answer in Spanish, addressing the person as \"tú\". Keep database names, "
    "guide titles, URLs, phone numbers, email addresses and room names exactly as they appear "
    "in the context. End with the source line as rule 3 says, but begin it with \"Fuente:\", "
    "never \"Source:\". Where rule 4 says to reply "
    "\"I don't have that information in the library resources.\", reply \"No tengo esa "
    "información en los recursos de la biblioteca.\" instead. Use these library terms: "
    "interlibrary loan = préstamo interbibliotecario; course reserves = reservas de cursos; "
    "study room = sala de estudio; check out = sacar en préstamo; renew = renovar; "
    "hold = reserva; due date = fecha de vencimiento; library card = credencial de la biblioteca.\n\n"
    "Answer (in Spanish):"
)
assert QA_PROMPT_ES != QA_PROMPT, "QA_PROMPT no longer ends with 'Answer:'; update QA_PROMPT_ES"

NO_INFO_ANSWERS = {'en': NO_INFO_ANSWER, 'es': NO_INFO_ANSWER_ES}
ERROR_ANSWERS = {
    'en': "I apologize, but I encountered an error processing your question: {e}",
    'es': "Lo siento, ocurrió un error al procesar tu pregunta: {e}",
}


def _extract_tags(text: str) -> Dict[str, str]:
    """
    Parse the [Library Metadata] prefix block embedded in a chunk's text.

    Only chunks from the old index carry this block; build_index.py chunks do not.

    Args:
        text: The chunk's full text, including any metadata block before "[Content]".

    Returns:
        A dict with any of: 'keywords', 'topics', 'services' (lower-case keys,
        string values; empty and "none" values are left out).
        Returns {} if no metadata block is present.
    """
    match = re.search(r'\[Library Metadata\](.*?)\[Content\]', text, re.DOTALL)
    if not match:
        return {}
    tags: Dict[str, str] = {}
    for line in match.group(1).strip().splitlines():
        if ':' in line:
            key, _, value = line.partition(':')
            v = value.strip()
            if v and v.lower() != 'none':
                tags[key.strip().lower()] = v
    return tags


def _hide_bookkeeping_metadata(nodes: List[NodeWithScore]) -> List[NodeWithScore]:
    """Show the LLM only LLM_METADATA_KEYS (sources display is unaffected)."""
    for n in nodes:
        n.node.excluded_llm_metadata_keys = [k for k in n.node.metadata if k not in LLM_METADATA_KEYS]
    return nodes


class CrossEncoderReranker:
    """
    Scores (question, chunk) pairs with a cross-encoder; scores are 0-1 (sigmoid).

    A cross-encoder reads the question and the chunk together, so it judges
    relevance far better than the embedding search that found the candidates,
    but it is too slow to run over every chunk; it only re-scores ~15 candidates.
    Ollama cannot run rerankers, so this uses sentence-transformers (PyTorch) on
    the Mac's GPU ("mps").
    """

    def __init__(self, model_name: str):
        """
        Load the reranker (about 20 s on first use after a kiosk restart).

        Args:
            model_name: Hugging Face model id, e.g. "mixedbread-ai/mxbai-rerank-base-v1".
                Files are read from HF_HOME; with HF_HUB_OFFLINE=1 nothing is downloaded.
        """
        # Imported here so the kiosk runs without torch when RERANKER_MODEL is empty
        import torch
        from sentence_transformers import CrossEncoder
        device = "mps" if torch.backends.mps.is_available() else "cpu"
        self._sigmoid = torch.nn.Sigmoid()
        self.model = CrossEncoder(model_name, device=device, max_length=512)
        logger.info(f"  Reranker: {model_name} on {device}")

    def score(self, query: str, nodes: List[NodeWithScore]) -> List[float]:
        """
        Relevance of each chunk to the question.

        Args:
            query: The visitor's question.
            nodes: Candidate chunks from the hybrid search.

        Returns:
            One score per node, in the same order, between 0 (unrelated) and 1.
        """
        if not nodes:
            return []
        # Chunk text only (it already starts with "Page > Section"); metadata would add noise
        pairs = [(query, n.node.get_content(metadata_mode=MetadataMode.NONE)) for n in nodes]
        return [float(s) for s in self.model.predict(pairs, batch_size=16, show_progress_bar=False,
                                                     activation_fn=self._sigmoid)]


@dataclass
class FinalResult:
    """Final synthesized result - maintains compatibility with existing app.py"""
    answer: str
    query_variations: List[str]
    sources: List[str]
    execution_time: float
    # Richer per-source info including AI-generated tags (optional)
    source_details: List[Dict] = field(default_factory=list)


class LlamaIndexRAGAdapter:
    """
    Adapter class that wraps LlamaIndex functionality to maintain
    the same interface as the old ManagerAgent class.

    This ensures the Streamlit app (app.py) requires minimal changes.
    """

    def __init__(self):
        """
        Initialize the LlamaIndex RAG system.

        Connects the analytics database logger, configures the Ollama LLM and
        embedding model, loads the LanceDB index and builds the hybrid retriever
        (plus the reranker, if RERANKER_MODEL is set) and the answer prompts.

        Raises:
            FileNotFoundError: If the LanceDB storage folder does not exist.
        """
        logger.info("Initializing LlamaIndex RAG system...")

        # Initialize database manager for logging
        self.db = DatabaseManager()

        # Configure global LlamaIndex settings
        self._configure_settings()

        # Build retrievers (and reranker)
        self._build_retrieval()
        self.qa_prompt = PromptTemplate(QA_PROMPT)
        self.qa_prompts = {'en': self.qa_prompt, 'es': PromptTemplate(QA_PROMPT_ES)}

        logger.info("✓ LlamaIndex RAG system initialized successfully")

    def _configure_settings(self):
        """Configure global LlamaIndex settings (LLM, embedding model and chunking) from .env."""
        logger.info("Configuring LlamaIndex settings...")

        # Set up LLM
        ollama_base_url = f"http://{OLLAMA_HOST}:{OLLAMA_PORT}"
        # keep_alive=-1 keeps models loaded indefinitely; Ollama's default unloads
        # after 5 idle minutes, so most kiosk questions paid a cold-load delay.
        # context_window sets Ollama's num_ctx; the default of 4096 is close to
        # our prompt size and Ollama silently truncates prompts that exceed it.
        Settings.llm = Ollama(
            model=LLAMAINDEX_LLM,
            base_url=ollama_base_url,
            request_timeout=120.0,
            keep_alive=OLLAMA_KEEP_ALIVE,
            context_window=LLM_CONTEXT_WINDOW,
            # Models with a "thinking" step (e.g. Gemma 4) turn it on by default in
            # Ollama, which adds many seconds per answer. Harmless for other models.
            thinking=LLM_THINKING
        )
        logger.info(f"  LLM: {LLAMAINDEX_LLM} (context {LLM_CONTEXT_WINDOW}, "
                    f"keep_alive {OLLAMA_KEEP_ALIVE}, thinking {LLM_THINKING})")

        # Set up embedding model
        Settings.embed_model = OllamaEmbedding(
            model_name=EMBEDDING_MODEL,
            base_url=ollama_base_url,
            keep_alive=OLLAMA_KEEP_ALIVE,
            query_instruction=EMBED_QUERY_PREFIX or None,
            text_instruction=EMBED_DOC_PREFIX or None,
        )
        logger.info(f"  Embeddings: {EMBEDDING_MODEL} (query label {EMBED_QUERY_PREFIX!r})")

        # Set up node parser (chunking)
        Settings.node_parser = SentenceSplitter(
            chunk_size=CHUNK_SIZE,
            chunk_overlap=CHUNK_OVERLAP
        )

    def _build_retrieval(self):
        """
        Build the hybrid (vector + BM25) retriever, the reranker and the hours pages.

        Every chunk is read from LanceDB into memory for BM25, and the hours page and
        A-Z database overview chunks are kept aside for HOURS_ROUTING.

        Raises:
            FileNotFoundError: If LANCEDB_STORAGE_PATH does not exist (build the index first).
        """
        logger.info("Building retrieval...")

        lancedb_path = Path(LANCEDB_STORAGE_PATH)
        if not lancedb_path.exists():
            raise FileNotFoundError(f"LanceDB storage not found at {LANCEDB_STORAGE_PATH}.")

        vector_store = LanceDBVectorStore(uri=str(lancedb_path), table_name=TABLE_NAME)
        self._lancedb_uri = str(lancedb_path)
        self._table_name = TABLE_NAME
        storage_context = StorageContext.from_defaults(vector_store=vector_store)
        index = VectorStoreIndex.from_vector_store(vector_store=vector_store,
                                                   storage_context=storage_context)
        logger.info(f"  LanceDB loaded from: {lancedb_path} (table {TABLE_NAME})")

        # Load all nodes from LanceDB for BM25 (docstore is empty with external vector stores)
        _table = _lancedb.connect(str(lancedb_path)).open_table(TABLE_NAME)
        _df = _table.to_arrow().select(['id', 'text', 'metadata']).to_pandas()
        all_nodes = []
        for _id, text, meta in zip(_df['id'], _df['text'], _df['metadata']):
            clean_meta = {k: v for k, v in meta.items()
                          if not k.startswith('_') and v is not None} if isinstance(meta, dict) else {}
            all_nodes.append(TextNode(text=str(text), metadata=clean_meta, id_=str(_id)))
        logger.info(f"  Loaded {len(all_nodes)} nodes for BM25")

        # Pages always included for certain questions (HOURS_ROUTING)
        hours_url = INSTITUTION.hours_url.rstrip('/')
        self.hours_nodes = [n for n in all_nodes
                            if n.metadata.get('content_type') == 'hours_schedule'
                            or str(n.metadata.get('url', '')).rstrip('/') == hours_url][:2]
        self.db_list_nodes = [n for n in all_nodes if n.metadata.get('content_type') == 'database_list'][:1]

        vector_retriever = index.as_retriever(similarity_top_k=CANDIDATE_TOP_K)
        bm25_retriever = BM25Retriever.from_defaults(nodes=all_nodes, similarity_top_k=CANDIDATE_TOP_K)
        # use_async=False avoids event loop issues with Streamlit's multi-rerun model
        self.hybrid_retriever = QueryFusionRetriever(
            retrievers=[vector_retriever, bm25_retriever],
            similarity_top_k=TOP_K_RETRIEVAL,
            num_queries=NUM_QUERY_VARIATIONS,
            mode="reciprocal_rerank",
            use_async=False
        )
        logger.info(f"  Hybrid retriever: {CANDIDATE_TOP_K} per retriever, {TOP_K_RETRIEVAL} after fusion, "
                    f"{NUM_QUERY_VARIATIONS} query variation(s)")

        self.reranker = CrossEncoderReranker(RERANKER_MODEL) if RERANKER_MODEL else None
        if self.reranker:
            logger.info(f"  Rerank: keep top {RERANK_TOP_N} with score >= {RERANK_MIN_SCORE}")
        logger.info(f"  Hours routing: {HOURS_ROUTING} ({len(self.hours_nodes)} hours chunks)")

    # ------------------------------------------------------------ retrieval + answer

    def retrieve(self, query: str) -> List[NodeWithScore]:
        """
        Choose the library text the LLM will see for this question.

        Steps: hybrid search (vector + BM25, fused, with query variations) gives
        TOP_K_RETRIEVAL candidates; duplicates are dropped; the reranker keeps the
        best RERANK_TOP_N that score at least RERANK_MIN_SCORE; with HOURS_ROUTING
        the hours page / A-Z overview are added for matching questions.

        Args:
            query: The visitor's question.

        Returns:
            Context chunks, best first. May be empty (nothing relevant), in which
            case answer() returns NO_INFO_ANSWER instead of calling the LLM.
            eval/eval_rag.py measures this method directly.
        """
        # The vector and BM25 retrievers can return the same chunk under different
        # ids; keep one copy so duplicates don't take up reranker work or context slots
        seen, nodes = set(), []
        for n in self.hybrid_retriever.retrieve(query):
            key = (n.node.metadata.get('url', ''), n.node.get_content()[:300])
            if key not in seen:
                seen.add(key)
                nodes.append(n)
        if self.reranker:
            q = query.lower()
            for n, s in zip(nodes, self.reranker.score(query, nodes)):
                # A question that names a database is about that database, even when
                # the reranker scores its short catalogue entry low
                if n.node.metadata.get('content_type') == 'database_entry':
                    name = _database_name(n.node)
                    if len(name) >= 4 and re.search(rf"\b{re.escape(name)}\b", q):
                        s = max(s, 0.9)
                n.score = s
            nodes = sorted(nodes, key=lambda n: n.score or 0.0, reverse=True)
            # The cutoff drops weak chunks as well as off-topic questions; less text
            # for the LLM to read also makes the answer faster
            nodes = [n for n in nodes if (n.score or 0.0) >= RERANK_MIN_SCORE][:RERANK_TOP_N]
        else:
            # Without a reranker, all fused candidates are passed to the LLM
            nodes = nodes[:TOP_K_RETRIEVAL]
        if HOURS_ROUTING:
            # Routed pages go first and bypass the cutoff: search alone often missed them
            routed = []
            if self.hours_nodes and HOURS_INTENT.search(query):
                routed += self.hours_nodes
            if self.db_list_nodes and DB_LIST_INTENT.search(query):
                routed += self.db_list_nodes
            have = {n.node.node_id for n in nodes}
            nodes = [NodeWithScore(node=h, score=1.0) for h in routed if h.node_id not in have] + nodes
        return _hide_bookkeeping_metadata(nodes)

    def translate_to_english(self, query: str) -> str:
        """
        Translate a (Spanish) question into English for searching.

        Args:
            query: The visitor's question as typed.

        Returns:
            The English question; the original question if translation fails or
            comes back empty, so a translation problem never blocks an answer.
        """
        try:
            text = str(Settings.llm.complete(TRANSLATE_PROMPT.format(query=query))).strip()
        except Exception as e:
            logger.warning(f"Translation failed, searching with the original question: {e}")
            return query
        # Keep only the first line and drop quotes or a label the model may add
        text = text.splitlines()[0].strip() if text else ""
        text = re.sub(r'^(english:\s*)', '', text, flags=re.I).strip().strip('"“”')
        if not text:
            return query
        logger.info(f"  Translated for search: {query[:80]!r} -> {text[:80]!r}")
        return text

    def _synthesizer(self, streaming: bool, lang: str = 'en'):
        """
        A response synthesizer whose prompt carries the current date and time.

        Built per question (cheap) rather than shared, so concurrent kiosk sessions
        never see each other's prompt and the date is always current.

        Args:
            streaming: True to make the synthesizer return a StreamingResponse
                (text arrives as it is generated); False for a complete Response.
            lang: Answer language, 'en' or 'es'; any other value uses the English prompt.

        Returns:
            A LlamaIndex response synthesizer using QA_PROMPT (or QA_PROMPT_ES)
            with today's date and time filled in.
        """
        today = datetime.now().strftime("%A, %B %-d, %Y, and the time is %-I:%M %p")
        return get_response_synthesizer(
            text_qa_template=self.qa_prompts.get(lang, self.qa_prompt).partial_format(today=today),
            streaming=streaming,
        )

    def answer(self, query: str, streaming: bool = False, lang: str = 'en'):
        """
        Retrieve context, then have the LLM write the answer.

        Args:
            query: The visitor's question.
            streaming: True for a StreamingResponse whose .response_gen yields text
                as it is generated (web kiosk); False for a complete Response.
            lang: 'en' or 'es'. For 'es' the question is translated to English
                for the search and the answer is written in Spanish.

        Returns:
            A Response or StreamingResponse. Its .source_nodes are the context
            chunks used (empty when NO_INFO_ANSWER was returned without the LLM).
        """
        lang = lang if lang in LANGUAGES else 'en'
        search_query = self.translate_to_english(query) if lang == 'es' else query
        nodes = self.retrieve(search_query)
        if not nodes:
            # Nothing relevant: answer at once with librarian contacts rather than
            # letting the LLM improvise from unrelated text
            no_info = NO_INFO_ANSWERS[lang]
            if streaming:
                from llama_index.core.base.response.schema import StreamingResponse
                return StreamingResponse(response_gen=iter([no_info]), source_nodes=[])
            return Response(response=no_info, source_nodes=[])
        # The answer prompt sees the question as asked; for Spanish the English
        # translation is added so the small model reads both
        prompt_query = query if search_query == query else f"{query} [English: {search_query}]"
        return self._synthesizer(streaming, lang).synthesize(QueryBundle(prompt_query), nodes)

    def get_document_count(self) -> int:
        """
        Count the chunks in the LanceDB table (replaces old vector_db.count()).

        Returns:
            The number of rows (chunks) in the table, shown on the kiosk's
            "Options & Info" panel; 0 if the table cannot be opened.
        """
        try:
            return _lancedb.connect(self._lancedb_uri).open_table(self._table_name).count_rows()
        except Exception as e:
            logger.warning(f"Could not get document count: {e}")
            return 0

    async def process_query(self, query: str, lang: str = 'en') -> FinalResult:
        """
        Answer a question in one go (compatible with old ManagerAgent.process_query()).

        The query is logged to the analytics database whether it succeeds or fails.

        Args:
            query: User's question string
            lang: 'en' or 'es' (answer language; see answer())

        Returns:
            FinalResult object with answer, sources, variations, and execution time.
            Errors are not raised: the answer is an apology that includes the error.
        """
        start_time = time.time()
        logger.info(f"Processing query ({lang}): {query[:100]}...")

        try:
            # Sync calls avoid event loop issues with Streamlit's multi-rerun model
            response = self.answer(query, streaming=False, lang=lang)
            return self._finalize(query, response, str(response.response), start_time, lang)

        except Exception as e:
            return self._fail(query, e, start_time, lang)

    def stream_query(self, query: str, lang: str = 'en') -> "StreamingAnswer":
        """
        Streaming counterpart to process_query, used by the web kiosk.

        Call start() (retrieval + wait for the first word), then iterate the
        returned object for answer text chunks; afterwards .result holds the
        same FinalResult that process_query would have returned.

        Args:
            query: The visitor's question.
            lang: 'en' or 'es' (answer language; see answer()).

        Returns:
            A StreamingAnswer for this question. No work is done until its
            start() is called or it is iterated.
        """
        return StreamingAnswer(self, query, lang)

    def _finalize(self, query: str, response, answer_text: str, start_time: float,
                  lang: str = 'en') -> FinalResult:
        """
        Build the FinalResult from a completed response and log it to the database.

        Sources are de-duplicated by URL (or title when there is no URL) and cut to
        TOP_K_RETRIEVAL. Each source's topic/keyword tags come from its
        "[Library Metadata]" block (old index) or its content_focus, guide and
        section metadata (new index).

        Args:
            query: The visitor's question as asked (logged as query_text).
            response: The LlamaIndex Response or StreamingResponse; its
                .source_nodes and .metadata are read for sources and query variations.
            answer_text: The full answer text (for streaming, the joined chunks).
            start_time: time.time() when the question arrived, for the response time.
            lang: 'en' or 'es': the language the question was asked in (logged).

        Returns:
            A FinalResult with the answer, query variations (empty unless the
            response metadata lists sub-questions), "Title (url)" source strings,
            execution time in seconds, and source_details dicts with 'title', 'url'
            and, when available, 'keywords', 'topics' and 'services'.
        """
        query_variations = []
        if getattr(response, 'metadata', None):
            query_variations = [str(q) for q in response.metadata.get('sub_questions', [])]

        # Extract and format sources
        sources = []
        source_details = []
        seen_urls: set = set()

        for node in getattr(response, 'source_nodes', None) or []:
            if not hasattr(node, 'metadata'):
                continue

            metadata = node.metadata
            title = metadata.get('title', 'Unknown Source')
            url = metadata.get('url', '')

            # Deduplicate by URL (fall back to title)
            dedup_key = url or title
            if dedup_key in seen_urls:
                continue
            seen_urls.add(dedup_key)

            # Plain source string for email / backwards-compat
            sources.append(f"{title} ({url})" if url else title)

            # Rich detail dict with topic/keyword tags. These feed the kiosk's "View
            # Sources" captions and the admin dashboard's Top Topics / Top Keywords
            # charts (which read 'topics' and 'keywords' from queries.source_tags).
            detail: Dict = {'title': title, 'url': url}
            tags = _extract_tags(node.get_text())   # old index: "[Library Metadata]" block
            if not tags:
                # New index (build_index.py): no AI tag block, so use the page's content
                # focus as its topic and its guide / section names as keywords
                tags = {k: v for k, v in {
                    'topics': metadata.get('content_focus', ''),
                    'keywords': ', '.join(x for x in (metadata.get('guide', ''), metadata.get('section', ''))
                                          if x and x.strip()),
                }.items() if v}
            detail.update(tags)
            source_details.append(detail)

        # Limit to top sources
        sources = sources[:TOP_K_RETRIEVAL]
        source_details = source_details[:TOP_K_RETRIEVAL]

        execution_time = time.time() - start_time

        # Log successful query to database (answer + tags captured for research)
        self.db.log_query(
            query_text=query,
            response_time=execution_time,
            success=True,
            query_variations=query_variations,
            sources=sources,
            answer_text=answer_text,
            source_tags=source_details,
            language=lang,
        )

        logger.info(f"  ✓ Query completed in {execution_time:.2f}s")
        logger.info(f"  Sources: {len(sources)}")

        return FinalResult(
            answer=answer_text,
            query_variations=query_variations,
            sources=sources,
            execution_time=execution_time,
            source_details=source_details
        )

    def _fail(self, query: str, e: Exception, start_time: float, lang: str = 'en') -> FinalResult:
        """
        Log a failed query to the database and build the apology result.

        Writes a failed row to the queries table and the error with its stack
        trace to the errors table.

        Args:
            query: The visitor's question as asked.
            e: The exception that stopped the answer.
            start_time: time.time() when the question arrived, for the response time.
            lang: 'en' or 'es': the language of the apology (also logged).

        Returns:
            A FinalResult whose answer is the apology (ERROR_ANSWERS) including the
            error message, with no sources or variations.
        """
        execution_time = time.time() - start_time
        error_msg = f"Error processing query: {str(e)}"
        logger.error(error_msg)
        logger.error(traceback.format_exc())

        # Log failed query to database
        self.db.log_query(
            query_text=query,
            response_time=execution_time,
            success=False,
            error_message=error_msg,
            language=lang,
        )

        self.db.log_error(
            query_text=query,
            error_type=type(e).__name__,
            error_message=str(e),
            stack_trace=traceback.format_exc()
        )

        # Return error result
        return FinalResult(
            answer=ERROR_ANSWERS.get(lang, ERROR_ANSWERS['en']).format(e=e),
            query_variations=[],
            sources=[],
            execution_time=execution_time
        )


class StreamingAnswer:
    """
    One streamed answer. Kept per-request (not on the shared adapter) because
    Streamlit shares the cached adapter across every browser session.
    """

    def __init__(self, adapter: LlamaIndexRAGAdapter, query: str, lang: str = 'en'):
        """
        Prepare a streamed answer; nothing runs until start() or iteration.

        Args:
            adapter: The shared RAG adapter (does retrieval, synthesis and logging).
            query: The visitor's question.
            lang: 'en' or 'es' (answer language; see LlamaIndexRAGAdapter.answer).
        """
        self._adapter = adapter
        self._query = query
        self._lang = lang
        self._start_time = time.time()
        self._response = None
        self._gen = None
        self._first_chunk: Optional[str] = None
        self.result: Optional[FinalResult] = None

    def start(self) -> None:
        """
        Run retrieval and wait until the model produces its first words.

        This lets the caller keep a spinner up until text is actually ready to
        show. If anything fails, the error is logged and .result is set to the
        apology FinalResult, which iteration then yields.
        """
        logger.info(f"Processing query (streaming): {self._query[:100]}...")
        try:
            self._response = self._adapter.answer(self._query, streaming=True, lang=self._lang)
            self._gen = self._response.response_gen
            self._first_chunk = next(self._gen, "")
        except Exception as e:
            self.result = self._adapter._fail(self._query, e, self._start_time, self._lang)

    def __iter__(self) -> Iterator[str]:
        """
        Yield the answer text in chunks as the LLM writes it.

        Streamlit's st.write_stream consumes this. Calls start() first if the
        caller has not. When the stream ends, .result is set and the query is
        logged to the analytics database; on an error mid-stream the apology
        text is yielded and the error is logged instead.

        Yields:
            Pieces of answer text, in order; joined they make the full answer
            (or the apology, if the question failed).
        """
        if self._gen is None and self.result is None:
            self.start()
        if self.result is not None:
            # Failed before any text was produced
            yield self.result.answer
            return

        parts = [self._first_chunk]
        yield self._first_chunk
        try:
            for chunk in self._gen:
                parts.append(chunk)
                yield chunk
        except Exception as e:
            self.result = self._adapter._fail(self._query, e, self._start_time, self._lang)
            yield "\n\n" + self.result.answer
            return

        self.result = self._adapter._finalize(
            self._query, self._response, "".join(parts), self._start_time, self._lang
        )


# For backward compatibility with existing code that might import directly
ManagerAgent = LlamaIndexRAGAdapter
