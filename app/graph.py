from app.observability import trace  # Decorator for tracing function execution without leaking data
from typing import TypedDict, Any
from langgraph.graph import StateGraph, START, END  # Workflow graph components for building the RAG pipeline
from app.aws import embed, answer  # Helpers to create embeddings and generate answers via Bedrock
from app.vector import search  # Searches Pinecone with tenant isolation and access control
from app.config import settings  # Cached application settings
from app.guardrails import check_input, check_output  # Input and output safety checks


class State(TypedDict, total=False):
    # Shared data dictionary passed between nodes in the workflow graph (all fields optional at any step)
    question: str  # User's current question
    principal: Any  # Authenticated user/caller info (tenant, groups, subject/user ID)
    passages: list  # Matching document chunks returned from vector search
    answer: str  # Final generated response text
    sources: list  # Formatted citation metadata shown alongside the answer
    status: str  # Outcome status (e.g., 'answered' or 'no_evidence')
    history: list  # Prior conversation messages for context


@trace("guard")  # Trace the input guardrail step
def guard(s):
    # Validate and return the user's question (raises an HTTP error if blocked)
    return {"question": check_input(s["question"])}


@trace("retrieve")  # Trace the document retrieval step
def retrieve(s):
    p = s["principal"]
    # Grab past user questions so short follow-ups (like "summarize that") keep context
    # Include the most recent user question for short follow-ups such as 'summarize that'.
    prior_questions = [m["content"] for m in s.get("history", []) if m["role"] == "user"]
    query = (
        (prior_questions[-1] + "\nFollow-up: " + s["question"])
        if prior_questions
        else s["question"]
    )
    # Embed the query and search only documents the user/tenant is allowed to access
    hits = search(p.tenant, embed(query), p.groups, p.subject)
    # Filter out low-relevance matches below the configured similarity threshold
    hits = [h for h in hits if h["score"] >= settings().min_relevance]
    # Build numbered source citations with short excerpts for the response
    sources = [
        {
            "index": i + 1,
            "document_id": h["metadata"].get("document_id", ""),
            "title": h["metadata"].get("title", ""),
            "page": h["metadata"].get("page", 1),
            "excerpt": h["metadata"].get("text", "")[:320],
        }
        for i, h in enumerate(hits)
    ]
    return {"passages": hits, "sources": sources}


def route(s):
    # Branch to answer generation if relevant passages were found; otherwise handle missing evidence
    return "generate" if s["passages"] else "no_evidence"


@trace("no_evidence")  # Trace the fallback path when no authorized documents match
def no_evidence(s):
    # Return a safe fallback response without guessing when supporting context is missing
    return {
        "answer": "I could not find supporting evidence in documents you are authorized to access.",
        "status": "no_evidence",
    }


@trace("generate")  # Trace the answer generation step
def generate(s):
    # Format retrieved passages with numbered labels [1], [2], etc., title, and page number
    evidence = "\n\n".join(
        f'[{i+1}] {h["metadata"].get("title", "Document")}, page {h["metadata"].get("page",1)}: {h["metadata"].get("text", "")}'
        for i, h in enumerate(s["passages"])
    )
    # Generate a grounded answer using the question, numbered evidence, and chat history
    return {
        "answer": answer(s["question"], evidence, s.get("history", [])),
        "status": "answered",
    }


@trace("validate")  # Trace the output guardrail check
def validate(s):
    # Scan the generated answer for sensitive data/secrets before returning it
    return {"answer": check_output(s["answer"])}


def make_graph():
    # Define the workflow graph using the State schema
    g = StateGraph(State)
    # Register each processing step as a named node
    for name, fn in [
        ("guard", guard),
        ("retrieve", retrieve),
        ("no_evidence", no_evidence),
        ("generate", generate),
        ("validate", validate),
    ]:
        g.add_node(name, fn)

    # Connect start -> guard -> retrieve
    g.add_edge(START, "guard")
    g.add_edge("guard", "retrieve")
    # Route dynamically after retrieval based on whether passages exist
    g.add_conditional_edges(
        "retrieve", route, {"generate": "generate", "no_evidence": "no_evidence"}
    )
    # Finish after validating generated answers or right after no_evidence
    g.add_edge("generate", "validate")
    g.add_edge("validate", END)
    g.add_edge("no_evidence", END)
    # Compile the graph into an executable workflow
    return g.compile()


# Build the compiled RAG graph once when the module is imported
graph = make_graph()


@trace("chat")  # Trace end-to-end chat calls
def chat(p, question, history=None):
    # Run the graph with the user principal, current question, and optional history
    r = graph.invoke({"principal": p, "question": question, "history": history or []})
    # Return a clean dictionary with the final answer, citations, and status
    return {
        "answer": r["answer"],
        "sources": r.get("sources", []),
        "status": r.get("status", "answered"),
    }