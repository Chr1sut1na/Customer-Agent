"""embedding 探测与索引健康度：错误分类、陈旧向量识别、全量重建。"""
import os
import tempfile
import unittest
from types import SimpleNamespace
from unittest import mock

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from database.models import (
    Base,
    Channel,
    CustomerServiceKnowledge,
    KnowledgeChunk,
    Shop,
)
from service.embedding_client import EmbeddingClient, EmbeddingProbeResult
from service.index_service import IndexService


class ProbeClassificationTests(unittest.TestCase):
    def test_missing_model_and_key_are_reported_without_network(self):
        missing_model = EmbeddingClient.probe("", "key", "")
        self.assertFalse(missing_model.ok)
        self.assertEqual(missing_model.error_kind, "model_name")

        missing_key = EmbeddingClient.probe("model", "", "")
        self.assertFalse(missing_key.ok)
        self.assertEqual(missing_key.error_kind, "api_key")

    def test_http_401_is_classified_as_auth_error(self):
        error = Exception("Error code: 401 - {'error': 'invalid api key'}")
        with mock.patch("openai.OpenAI", side_effect=error):
            result = EmbeddingClient.probe("model", "key", "https://x.test/v1")
        self.assertFalse(result.ok)
        self.assertEqual(result.error_kind, "api_key")
        self.assertIn("401", result.safe_message)

    def test_http_404_is_classified_as_model_error(self):
        error = Exception("Error code: 404 - model not found")
        with mock.patch("openai.OpenAI", side_effect=error):
            result = EmbeddingClient.probe("model", "key", "https://x.test/v1")
        self.assertEqual(result.error_kind, "model_name")

    def test_timeout_is_classified(self):
        with mock.patch("openai.OpenAI", side_effect=Exception("Request timed out")):
            result = EmbeddingClient.probe("model", "key", "https://x.test/v1")
        self.assertEqual(result.error_kind, "timeout")

    def test_connection_error_is_classified(self):
        with mock.patch(
            "openai.OpenAI", side_effect=Exception("Connection error while calling")
        ):
            result = EmbeddingClient.probe("model", "key", "https://x.test/v1")
        self.assertEqual(result.error_kind, "network")

    def test_successful_probe_reports_dimension_and_latency(self):
        response = SimpleNamespace(
            data=[SimpleNamespace(index=0, embedding=[0.1] * 8)]
        )
        client = mock.MagicMock()
        client.embeddings.create.return_value = response
        with mock.patch("openai.OpenAI", return_value=client):
            result = EmbeddingClient.probe("model", "key", "https://x.test/v1")
        self.assertTrue(result.ok)
        self.assertEqual(result.dim, 8)
        self.assertGreaterEqual(result.latency_ms, 0)
        self.assertIn("8 维", result.safe_message)

    def test_dimension_mismatch_is_reported(self):
        response = SimpleNamespace(
            data=[SimpleNamespace(index=0, embedding=[0.1] * 8)]
        )
        client = mock.MagicMock()
        client.embeddings.create.return_value = response
        with mock.patch("openai.OpenAI", return_value=client):
            result = EmbeddingClient.probe("model", "key", "https://x.test/v1", expected_dim=1024)
        self.assertFalse(result.ok)
        self.assertEqual(result.error_kind, "dim_mismatch")
        self.assertIn("1024", result.safe_message)


class FakeEmbedding:
    def __init__(self, model_name="model-a", dim=4):
        self.model_name = model_name
        self.dim = dim

    def _vector(self, text):
        return [1.0, 0.0, 0.0, 0.0] if "物流" in text else [0.0, 1.0, 0.0, 0.0]

    def embed_documents(self, texts):
        return [self._vector(text) for text in texts]

    def embed_query(self, text):
        return self._vector(text)


class IndexStatusTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        db_path = os.path.join(self.tmp.name, "test.db")
        self.engine = create_engine(f"sqlite:///{db_path}")
        # Windows 上未释放的连接会让临时目录清理失败，必须在删除前 dispose。
        self.addCleanup(self.engine.dispose)
        Base.metadata.create_all(self.engine)
        self.Session = sessionmaker(bind=self.engine)
        self.manager = SimpleNamespace(Session=self.Session, engine=self.engine)

        with self.Session() as session:
            channel = Channel(channel_name="douyin")
            session.add(channel)
            session.commit()
            shop = Shop(channel_id=channel.id, shop_id="1001", shop_name="店铺A")
            session.add(shop)
            session.commit()
            self.shop_id = shop.id

    def _service(self, embedding):
        service = IndexService(persist_dir=os.path.join(self.tmp.name, "chroma"))
        service._embedding = embedding
        service._store = None
        service._components_ready = True
        return service

    def _add_chunk(self, uid, model_name, dim, text="物流说明"):
        import numpy as np

        with self.Session() as session:
            session.add(
                KnowledgeChunk(
                    uid=uid,
                    shop_id=self.shop_id,
                    source_type="customer_service",
                    source_id=1,
                    chunk_index=0,
                    text=text,
                    text_hash="x",
                    token_count=len(text),
                    embedding=np.asarray([1.0, 0.0, 0.0, 0.0], dtype=np.float32).tobytes(),
                    embedding_model=model_name,
                    embedding_dim=dim,
                    enabled=True,
                )
            )
            session.commit()

    def test_status_counts_stale_vectors(self):
        self._add_chunk("cs:1:0", "model-a", 4)
        self._add_chunk("cs:2:0", "model-b", 4)
        self._add_chunk("cs:3:0", "model-a", 8)
        service = self._service(FakeEmbedding("model-a", 4))
        with mock.patch("service.index_service.db_manager", self.manager):
            status = service.status()
        self.assertTrue(status["enabled"])
        self.assertEqual(status["chunk_total"], 3)
        self.assertEqual(status["chunk_stale"], 2)
        self.assertEqual(status["shop_count"], 1)
        self.assertEqual(status["backend"], "numpy")

    def test_status_reports_disabled_when_components_missing(self):
        service = IndexService(persist_dir=os.path.join(self.tmp.name, "chroma"))
        with mock.patch.object(service, "_ensure_components", return_value=False):
            status = service.status()
        self.assertFalse(status["enabled"])
        self.assertIn("未启用", status["error"])

    def test_numpy_search_skips_vectors_from_other_models(self):
        self._add_chunk("cs:1:0", "model-old", 4, text="物流说明")
        self._add_chunk("cs:2:0", "model-a", 4, text="物流说明")
        service = self._service(FakeEmbedding("model-a", 4))
        with mock.patch("service.index_service.db_manager", self.manager):
            hits = service._numpy_search(self.shop_id, [1.0, 0.0, 0.0, 0.0], 5, 0.0)
        self.assertEqual([hit["uid"] for hit in hits], ["cs:2:0"])

    def test_rebuild_all_visits_every_shop_with_knowledge(self):
        self._add_chunk("cs:1:0", "model-a", 4)
        service = self._service(FakeEmbedding("model-a", 4))
        seen = []
        with mock.patch("service.index_service.db_manager", self.manager):
            summary = service.rebuild_all(
                progress=lambda done, total, shop_id: seen.append(shop_id)
            )
        self.assertEqual(summary["shops"], 1)
        self.assertEqual(summary["ok"], 1)
        self.assertEqual(seen, [self.shop_id])

    def test_rebuild_all_reports_disabled(self):
        service = IndexService(persist_dir=os.path.join(self.tmp.name, "chroma"))
        with mock.patch.object(service, "_ensure_components", return_value=False):
            summary = service.rebuild_all()
        self.assertEqual(summary["shops"], 0)
        self.assertIn("未启用", summary["error"])

    def test_refresh_resets_components(self):
        service = self._service(FakeEmbedding())
        service.refresh()
        self.assertFalse(service._components_ready)
        self.assertIsNone(service._embedding)
        self.assertIsNone(service._store)


class SettingUiEmbeddingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PyQt6.QtWidgets import QApplication

        cls.app = QApplication.instance() or QApplication([])

    def test_card_round_trips_embedding_config(self):
        from ui.setting_ui import EmbeddingConfigCard

        card = EmbeddingConfigCard()
        source = {
            "enabled": True,
            "vector_backend": "numpy",
            "model_name": "BAAI/bge-m3",
            "api_key": "key",
            "api_base": "https://api.siliconflow.cn/v1",
            "allow_local_endpoint": True,
            "dim": 1024,
            "batch_size": 16,
            "query_timeout": 2.0,
            "build_timeout": 90.0,
            "top_k": 8,
            "min_score": 0.5,
        }
        card.setConfig(source)
        draft = card.getConfig()
        for field, expected in source.items():
            self.assertEqual(draft[field], expected, field)

    def test_model_change_is_detected_against_saved_values(self):
        from ui.setting_ui import EmbeddingConfigCard

        card = EmbeddingConfigCard()
        card.setConfig({"model_name": "BAAI/bge-m3", "dim": 1024})
        self.assertFalse(card.model_changed())
        card.model_combo.setCurrentText("text-embedding-3-small")
        self.assertTrue(card.model_changed())
        card.model_combo.setCurrentText("BAAI/bge-m3")
        card.dim_spin.setValue(768)
        self.assertTrue(card.model_changed())

    def test_invalid_draft_disables_test_button(self):
        from ui.setting_ui import EmbeddingConfigCard

        card = EmbeddingConfigCard()
        card.setConfig({"enabled": True, "model_name": "m", "api_key": "k"})
        self.assertTrue(card.test_btn.isEnabled())
        card.min_score_spin.setValue(1.0)
        card.api_base_edit.setText("http://localhost:11434/v1")
        self.assertFalse(card.test_btn.isEnabled())


if __name__ == "__main__":
    unittest.main()
