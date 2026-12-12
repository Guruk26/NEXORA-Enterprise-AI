from app.observability import trace  # Decorator that records execution traces without leaking data
import logging
import time
from functools import lru_cache  # Caches the initialized index object so we don't recreate it every call
from pinecone import Pinecone, ServerlessSpec  # Pinecone client and serverless index configuration
from app.config import settings  # Cached application settings


log = logging.getLogger(__name__)  # Module logger for status and diagnostic messages


@lru_cache(maxsize=1)  # Cache a single index connection for the lifetime of the process
def index():
    """Return an initialized Pinecone index. Safe for repeated requests in one process."""
    s = settings()
    # Make sure required Pinecone credentials and index name are configured
    if not s.pinecone_api_key:
        raise RuntimeError("PINECONE_API_KEY is missing from .env")
    if not s.pinecone_index_name:
        raise RuntimeError("PINECONE_INDEX_NAME is missing from .env")

    pc = Pinecone(api_key=s.pinecone_api_key)  # Initialize the Pinecone client
    name = s.pinecone_index_name

    # Check if the index already exists; only create it if Pinecone returns a 404 (not found)
    try:
        info = pc.describe_index(name)
    except Exception as exc:
        # Re-raise auth, network, or other errors instead of hiding them
        if getattr(exc, 'status', None) != 404:
            raise
        log.info('Creating Pinecone index %s (dimension=%d, metric=cosine)', name, s.embed_dim)
        try:
            # Create a serverless Pinecone index matching our embedding size and cosine similarity
            pc.create_index(
                name=name,
                dimension=s.embed_dim,
                metric='cosine',
                spec=ServerlessSpec(cloud=s.pinecone_cloud, region=s.pinecone_region),
            )
        except Exception as create_exc:
            # Ignore 409 (already exists) in case another worker created it at the same moment
            if getattr(create_exc, 'status', None) != 409:
                raise
        info = pc.describe_index(name)

    # Verify the existing index matches the expected vector dimension
    if int(info.dimension) != s.embed_dim:
        raise ValueError(
            f'Pinecone index {name} dimension={info.dimension}, expected {s.embed_dim}. '
            'Use a different index name or matching EMBED_DIM.'
        )

    # Verify the existing index uses cosine similarity
    if str(info.metric).lower() != 'cosine':
        raise ValueError(f'Pinecone index {name} must use cosine metric, got {info.metric}')

    # Poll every 3 seconds until Pinecone marks the index ready, or time out
    deadline = time.monotonic() + s.pinecone_ready_timeout
    while not pc.describe_index(name).status['ready']:
        if time.monotonic() >= deadline:
            raise TimeoutError(f'Pinecone index {name} was not ready within {s.pinecone_ready_timeout}s')
        time.sleep(3)

    log.info('Pinecone index %s ready', name)
    return pc.Index(name)  # Return a client handle ready for reading/writing vectors


def namespace(tenant):
    # Prefix tenant IDs to isolate each organization's vectors inside the same Pinecone index
    return 'tenant-' + tenant


@trace("upsert")  # Trace vector insert/update calls
def upsert(tenant, records):
    # Insert or update vector records inside that tenant's namespace
    return index().upsert(vectors=records, namespace=namespace(tenant))


@trace("search")  # Trace similarity search calls
def search(tenant, vector, groups, owner, limit=5):
    # Access-control filter: allow matches if the user's group is permitted OR the user owns the document
    acl = {
        '$or': [
            {'allowed_groups': {'$in': list(groups)}},
            {'owner_sub': {'$eq': owner}},
        ]
    }
    # Search for the top `limit` similar vectors within the tenant's namespace and access rules
    result = index().query(
        vector=vector,
        top_k=limit,
        include_metadata=True,
        namespace=namespace(tenant),
        filter=acl,
    )
    # Format matched vectors into clean dictionaries for the caller
    return [
        {'id': m.id, 'score': m.score, 'metadata': m.metadata or {}}
        for m in result.matches
    ]


def delete_document(tenant, ids):
    # Delete specific vector IDs from the tenant's namespace (do nothing if `ids` is empty)
    if ids:
        index().delete(ids=ids, namespace=namespace(tenant))