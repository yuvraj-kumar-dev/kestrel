"""Job keywords and the synonyms ATS software and recruiters treat as the same skill.

Used by the drafter (which job keywords the profile supports, so the resume can use the job's
own wording), the verifier (a bullet may say "retrieval-augmented generation" when its fact says
"RAG"), and the ATS report (keyword match rate).
"""

from __future__ import annotations

import re
from functools import cache

# Each group is one skill. The first form is the usual short name.
SYNONYMS: list[tuple[str, ...]] = [
    ("RAG", "retrieval-augmented generation", "retrieval augmented generation"),
    ("LLM", "LLMs", "large language model", "large language models"),
    ("GenAI", "generative AI", "gen AI"),
    ("ML", "machine learning"),
    ("AI", "artificial intelligence"),
    ("NLP", "natural language processing"),
    ("CV", "computer vision"),
    ("DL", "deep learning"),
    ("LLM evaluation", "LLM evals", "model evaluation", "evals"),
    ("fine-tuning", "fine tuning", "finetuning", "fine-tuned", "fine tuned"),
    ("prompt engineering", "prompting", "prompt design"),
    ("vector database", "vector databases", "vector DB", "vector store", "vector stores"),
    ("embeddings", "embedding models", "text embeddings"),
    ("PostgreSQL", "Postgres"),
    ("Kubernetes", "K8s"),
    ("GCP", "Google Cloud", "Google Cloud Platform"),
    ("AWS", "Amazon Web Services"),
    ("Azure", "Microsoft Azure"),
    ("JavaScript", "JS"),
    ("TypeScript", "TS"),
    ("scikit-learn", "sklearn", "scikit learn"),
    ("Hugging Face", "HuggingFace", "Hugging Face Transformers", "HuggingFace Transformers", "transformers"),
    ("CI/CD", "continuous integration", "CI", "continuous delivery"),
    ("REST API", "REST APIs", "RESTful API", "RESTful APIs"),
    ("Node.js", "NodeJS", "Node"),
    ("Next.js", "NextJS"),
    ("PyTorch", "Torch"),
    ("TensorFlow", "TF"),
    ("MLOps", "ML Ops", "ML operations"),
    ("A/B testing", "A/B tests", "AB testing"),
    ("ETL", "ELT", "data pipelines", "data pipeline"),
    ("speech-to-text", "STT", "speech recognition", "ASR"),
    ("text-to-speech", "TTS", "speech synthesis"),
    ("agents", "AI agents", "agentic systems", "agentic workflows", "LLM agents"),
    ("tool calling", "function calling", "tool use"),
    ("guardrails", "LLM guardrails", "safety filters"),
]
# Broader terms a profile supports when it shows one of the narrower ones: LLM work is GenAI work,
# PyTorch work is machine learning. Never the other way round.
BROADER: dict[str, tuple[str, ...]] = {
    "GenAI": ("LLM", "RAG", "agents", "prompt engineering", "LangChain", "LangGraph", "LlamaIndex", "guardrails",
              "LLM evaluation"),
    "ML": ("PyTorch", "TensorFlow", "Keras", "JAX", "scikit-learn", "XGBoost", "LightGBM", "CatBoost", "DL", "NLP",
           "CV", "LLM", "fine-tuning", "Hugging Face"),
    "DL": ("PyTorch", "TensorFlow", "Keras", "JAX", "CNN", "BERT", "DistilBERT", "ResNet", "Hugging Face"),
    "NLP": ("BERT", "DistilBERT", "LLM", "RAG", "text classification", "named entity recognition"),
    "AI": ("ML", "GenAI", "LLM", "RAG", "PyTorch", "TensorFlow", "NLP", "CV", "agents"),
    "cloud": ("AWS", "GCP", "Azure"),
    "data science": ("data scientist", "pandas", "scikit-learn", "XGBoost", "forecasting", "statistics"),
    "MLOps": ("MLflow", "Kubeflow", "SageMaker", "Vertex AI"),
    "vector database": ("FAISS", "ChromaDB", "Chroma", "Pinecone", "Weaviate", "Qdrant", "Milvus", "pgvector"),
}
# Ambiguous short forms only count when written exactly like this (case-sensitive).
_CASE_SENSITIVE = {"CV", "CI", "TS", "TF", "JS", "DL", "AI", "ML", "Node"}


def _norm(term: str) -> str:
    return re.sub(r"\s+", " ", term.strip().lower())


@cache
def _groups() -> dict[str, tuple[str, ...]]:
    out = {}
    for group in SYNONYMS:
        for form in group:
            out[_norm(form)] = group
    return out


def forms(term: str) -> tuple[str, ...]:
    """Every spelling of the skill, the term itself included."""
    return _groups().get(_norm(term), (term,))


def canonical(term: str) -> str:
    return forms(term)[0]


def _has_form(text: str, form: str) -> bool:
    if form in _CASE_SENSITIVE:
        return re.search(rf"(?<![A-Za-z0-9]){re.escape(form)}(?![A-Za-z0-9])", text) is not None
    return re.search(rf"(?<![a-z0-9]){re.escape(form.lower())}(?![a-z0-9])", text.lower()) is not None


def mentions(text: str, term: str, literal: bool = False) -> bool:
    """Does text name this skill (in any spelling, unless literal)?"""
    if not term.strip():
        return False
    return _has_form(text, term) if literal else any(_has_form(text, f) for f in forms(term))


def supports(text: str, term: str) -> bool:
    """Does text show this skill, directly or through a narrower one (LLM -> GenAI)?"""
    if mentions(text, term):
        return True
    return any(mentions(text, n) for n in BROADER.get(canonical(term), ()))


def _squash(text: str) -> str:
    return re.sub(r"[^a-z0-9+#]", "", text.lower())


def display(term: str, known: list[str] | tuple[str, ...] = ()) -> str:
    """How to write a keyword. A posting that writes it in lower case ("genai", "langchain") gets
    the profile's own spelling, else the usual one ("GenAI"); a deliberate spelling is kept."""
    if term != term.lower():
        return term
    for spelling in [*known, *forms(term)]:
        if _squash(spelling) == _squash(term) and spelling != spelling.lower():
            return spelling
    return term


def job_keywords(requirements: dict) -> list[str]:
    """The job's hard keywords, must-have skills first, one per skill (first spelling seen)."""
    seen, out = set(), []

    def add(term: str | None):
        if not term or len(term) > 40:
            return
        key = _norm(canonical(term))
        if key not in seen:
            seen.add(key)
            out.append(term.strip())

    reqs = requirements.get("requirements", [])
    for r in reqs:
        if r.get("kind") == "must":
            add(r.get("skill"))
    for t in requirements.get("tech_stack", []):
        add(t)
    for r in reqs:
        add(r.get("skill"))
    return out


def profile_text(profile) -> str:
    """Everything the profile says, for 'does the profile support this keyword'."""
    parts = [s.name for s in profile.skills] + profile.skill_names()
    parts += [profile.identity.headline] + [e.title for e in profile.experience]
    parts += [f.text for f in profile.facts().values()]
    parts += [p.name for p in profile.projects]
    parts += [e.degree for e in profile.education]
    return "\n".join(parts)


def split_supported(keywords: list[str], profile) -> tuple[list[str], list[str]]:
    """(keywords the profile supports, keywords it does not)."""
    text = profile_text(profile)
    yes = [k for k in keywords if supports(text, k)]
    return yes, [k for k in keywords if k not in yes]
