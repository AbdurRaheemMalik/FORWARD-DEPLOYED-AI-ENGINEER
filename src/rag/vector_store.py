"""Vector index abstraction (Exercise 4.3.1), stored in Chroma. Exercise 4.3.2 queries
this class; only this module knows about Chroma."""
import chromadb

COLLECTION = "policy_chunks"


class VectorStore:
    def __init__(self, path):
        self.client = chromadb.PersistentClient(path=str(path))

    def _collection(self):
        # Cosine distance, so search scores are cosine similarity (1 - distance).
        return self.client.get_or_create_collection(COLLECTION, metadata={"hnsw:space": "cosine"})

    def rebuild(self, records):
        """Full rebuild: drop the collection and add every record again, so a rerun
        never adds duplicates."""
        if COLLECTION in [c.name for c in self.client.list_collections()]:
            self.client.delete_collection(COLLECTION)
        records = list(records)
        if records:
            self._collection().add(
                ids=[r["id"] for r in records],
                embeddings=[r["vector"] for r in records],
                documents=[r["text"] for r in records],
                # Chroma metadata cannot hold None.
                metadatas=[{k: v for k, v in r["metadata"].items() if v is not None} for r in records])

    def count(self):
        return self._collection().count()

    def records(self):
        got = self._collection().get(include=["embeddings", "documents", "metadatas"])
        return [{"id": i, "vector": [float(x) for x in e], "text": d, "metadata": m}
                for i, e, d, m in zip(got["ids"], got["embeddings"], got["documents"], got["metadatas"])]

    def search(self, vector, top_k=5):
        """[(cosine similarity, record)], best first."""
        got = self._collection().query(query_embeddings=[vector], n_results=top_k,
                                       include=["embeddings", "documents", "metadatas", "distances"])
        return [(1 - dist, {"id": i, "vector": [float(x) for x in e], "text": d, "metadata": m})
                for i, e, d, m, dist in zip(got["ids"][0], got["embeddings"][0], got["documents"][0],
                                            got["metadatas"][0], got["distances"][0])]
