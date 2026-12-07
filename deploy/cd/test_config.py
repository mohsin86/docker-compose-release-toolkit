import unittest

from config import load_config, validate


class ConfigTests(unittest.TestCase):
    def test_defaults_are_generic(self):
        cfg = load_config(env={}, config_file="/nonexistent/config.json")
        self.assertEqual(cfg.registry, "ghcr.io")
        self.assertEqual(cfg.migration_tool, "prisma")
        self.assertEqual(cfg.image_repo, "ghcr.io/example/my-app")
        self.assertEqual(cfg.db_host, "db.example.com")

    def test_env_overrides(self):
        cfg = load_config(env={"APP_SLUG": "shop", "IMAGE_REPO": "ghcr.io/acme/shop", "DB_HOST": "db.acme.example"}, config_file="/nonexistent/config.json")
        self.assertEqual(cfg.app_slug, "shop")
        self.assertEqual(cfg.image_repo, "ghcr.io/acme/shop")
        self.assertEqual(cfg.db_host, "db.acme.example")
        self.assertEqual(cfg.image_repo_pattern, r"ghcr\.io/acme/shop@sha256:[a-f0-9]{64}")

    def test_single_writer_statement_derived_from_slug(self):
        cfg = load_config(env={"APP_SLUG": "my-shop"}, config_file="/nonexistent/config.json")
        self.assertEqual(cfg.single_writer_text, "MY_SHOP_IS_ONLY_PRODUCTION_WRITER")

    def test_non_ghcr_registry_rejected(self):
        cfg = load_config(overrides={"registry": "docker.io"}, env={}, config_file="/nonexistent/config.json")
        self.assertRaises(ValueError, validate, cfg)

    def test_non_prisma_tool_rejected(self):
        cfg = load_config(overrides={"migration_tool": "flyway"}, env={}, config_file="/nonexistent/config.json")
        self.assertRaises(ValueError, validate, cfg)

    def test_strict_requires_reviewed_baseline(self):
        cfg = load_config(env={}, config_file="/nonexistent/config.json")
        self.assertRaises(ValueError, validate, cfg, strict=True)

    def test_strict_passes_with_baseline(self):
        cfg = load_config(
            overrides={"initial_image_id": "sha256:" + "a" * 64},
            env={},
            config_file="/nonexistent/config.json",
        )
        validate(cfg, strict=True)

    def test_unknown_key_rejected(self):
        self.assertRaises(ValueError, load_config, overrides={"not_a_setting": 1}, env={}, config_file="/nonexistent/config.json")

    def test_error_names_field_not_value(self):
        cfg = load_config(overrides={"registry": "docker.io"}, env={}, config_file="/nonexistent/config.json")
        try:
            validate(cfg)
        except ValueError as e:
            self.assertEqual(str(e), "registry: v2.0 supports ghcr.io only")
            self.assertNotIn("docker.io", str(e))


if __name__ == "__main__":
    unittest.main()
