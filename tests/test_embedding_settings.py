"""向量检索配置：校验、端点信任、探测分类与索引健康度测试。"""
import os
import unittest
from unittest import mock

from service.embedding_settings import (
    EmbeddingSettingsError,
    env_overrides,
    fingerprint,
    inspect_embedding_draft,
    normalize_api_base,
    normalize_settings,
)


class NormalizeSettingsTests(unittest.TestCase):
    def test_full_config_round_trips(self):
        settings = normalize_settings(
            {
                "enabled": True,
                "vector_backend": "CHROMA",
                "model_name": "  BAAI/bge-m3  ",
                "api_key": " key ",
                "api_base": "https://api.siliconflow.cn/v1/",
                "dim": 1024,
                "batch_size": 32,
                "query_timeout": 1.5,
                "build_timeout": 60.0,
                "top_k": 5,
                "min_score": 0.45,
            }
        )
        self.assertTrue(settings.enabled)
        self.assertEqual(settings.vector_backend, "chroma")
        self.assertEqual(settings.model_name, "BAAI/bge-m3")
        self.assertEqual(settings.api_key, "key")
        self.assertEqual(settings.api_base, "https://api.siliconflow.cn/v1")
        self.assertTrue(settings.usable)

    def test_defaults_fill_missing_fields(self):
        settings = normalize_settings({})
        self.assertFalse(settings.enabled)
        self.assertEqual(settings.vector_backend, "auto")
        self.assertEqual(settings.batch_size, 32)
        self.assertEqual(settings.top_k, 5)
        self.assertEqual(settings.min_score, 0.35)

    def test_rejects_unknown_backend(self):
        with self.assertRaises(EmbeddingSettingsError) as ctx:
            normalize_settings({"vector_backend": "faiss"})
        self.assertEqual(ctx.exception.code, "invalid_backend")

    def test_rejects_out_of_range_numbers(self):
        cases = [
            ({"min_score": 1.5}, "invalid_number"),
            ({"min_score": -0.1}, "invalid_number"),
            ({"top_k": 0}, "invalid_number"),
            ({"batch_size": 0}, "invalid_number"),
            ({"dim": -1}, "invalid_number"),
            ({"query_timeout": 0}, "invalid_number"),
            ({"build_timeout": 0}, "invalid_number"),
            ({"top_k": "abc"}, "invalid_number"),
        ]
        for payload, code in cases:
            with self.subTest(payload=payload):
                with self.assertRaises(EmbeddingSettingsError) as ctx:
                    normalize_settings(payload)
                self.assertEqual(ctx.exception.code, code)

    def test_enabled_without_model_name_is_rejected(self):
        with self.assertRaises(EmbeddingSettingsError) as ctx:
            normalize_settings({"enabled": True, "model_name": "   "})
        self.assertEqual(ctx.exception.code, "missing_model_name")

    def test_usable_requires_key(self):
        settings = normalize_settings({"enabled": True, "model_name": "m"})
        self.assertFalse(settings.usable)


class EndpointTrustTests(unittest.TestCase):
    def test_remote_https_is_accepted(self):
        self.assertEqual(
            normalize_api_base("https://api.openai.com/v1", False),
            "https://api.openai.com/v1",
        )

    def test_remote_http_is_rejected(self):
        with self.assertRaises(EmbeddingSettingsError) as ctx:
            normalize_api_base("http://api.example.com/v1", False)
        self.assertEqual(ctx.exception.code, "insecure_api_base")

    def test_local_endpoint_requires_explicit_opt_in(self):
        for base in (
            "http://localhost:11434/v1",
            "http://127.0.0.1:8080/v1",
            "http://192.168.1.10:8000/v1",
            "https://10.0.0.5/v1",
        ):
            with self.subTest(base=base):
                with self.assertRaises(EmbeddingSettingsError) as ctx:
                    normalize_api_base(base, False)
                self.assertEqual(ctx.exception.code, "endpoint_trust_required")

    def test_local_endpoint_allowed_after_opt_in(self):
        base = "http://localhost:11434/v1"
        self.assertEqual(normalize_api_base(base, True), base)

    def test_credentials_in_url_are_rejected(self):
        with self.assertRaises(EmbeddingSettingsError):
            normalize_api_base("https://user:pass@api.example.com/v1", True)

    def test_query_and_fragment_are_rejected(self):
        for base in ("https://api.example.com/v1?x=1", "https://api.example.com/v1#a"):
            with self.subTest(base=base):
                with self.assertRaises(EmbeddingSettingsError):
                    normalize_api_base(base, True)

    def test_empty_base_is_allowed(self):
        self.assertEqual(normalize_api_base("", False), "")


class InspectDraftTests(unittest.TestCase):
    def test_disabled_state(self):
        self.assertEqual(inspect_embedding_draft({"enabled": False})["state"], "disabled")

    def test_incomplete_states(self):
        self.assertEqual(
            inspect_embedding_draft({"enabled": True})["state"], "incomplete"
        )
        self.assertEqual(
            inspect_embedding_draft(
                {"enabled": True, "model_name": "m"}
            )["state"],
            "incomplete",
        )

    def test_ready_state(self):
        state = inspect_embedding_draft(
            {"enabled": True, "model_name": "m", "api_key": "k"}
        )
        self.assertEqual(state["state"], "ready")
        self.assertIsNotNone(state["settings"])

    def test_invalid_state(self):
        state = inspect_embedding_draft({"enabled": True, "min_score": 9})
        self.assertEqual(state["state"], "invalid")
        self.assertIn("最低相似度", state["message"])


class EnvOverrideTests(unittest.TestCase):
    def test_no_overrides_by_default(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertEqual(env_overrides(), [])

    def test_detects_overridden_fields(self):
        with mock.patch.dict(
            os.environ,
            {"EMBEDDING_MODEL": "x", "EMBEDDING_API_KEY": "y"},
            clear=True,
        ):
            fields = {item["field"] for item in env_overrides()}
        self.assertEqual(fields, {"model_name", "api_key"})


class FingerprintTests(unittest.TestCase):
    def test_fingerprint_changes_with_model_or_dim(self):
        base = normalize_settings({"model_name": "m", "dim": 1024})
        same = normalize_settings({"model_name": "m", "dim": 1024})
        other_model = normalize_settings({"model_name": "n", "dim": 1024})
        other_dim = normalize_settings({"model_name": "m", "dim": 768})
        self.assertEqual(fingerprint(base), fingerprint(same))
        self.assertNotEqual(fingerprint(base), fingerprint(other_model))
        self.assertNotEqual(fingerprint(base), fingerprint(other_dim))


if __name__ == "__main__":
    unittest.main()
