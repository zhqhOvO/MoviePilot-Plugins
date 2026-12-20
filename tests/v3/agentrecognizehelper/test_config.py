"""配置规范化与分组表单测试。"""

from __future__ import annotations

import importlib
import json
import sys
import types
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]
PLUGIN_DIR = REPO_ROOT / "plugins.v3" / "agentrecognizehelper"


class ConfigTests(unittest.TestCase):
    """验证跨版本配置输入不会改变插件的安全默认值。"""

    @classmethod
    def setUpClass(cls) -> None:
        """以合成包导入纯配置模块，避免加载 MoviePilot 宿主入口。"""
        cls.package_name = "agentrecognizehelper_config_testpkg"
        package = types.ModuleType(cls.package_name)
        package.__path__ = [str(PLUGIN_DIR)]
        sys.modules[cls.package_name] = package
        cls.config = importlib.import_module(f"{cls.package_name}.config")

    @classmethod
    def tearDownClass(cls) -> None:
        """清理合成包及其子模块。"""
        for name in list(sys.modules):
            if name == cls.package_name or name.startswith(cls.package_name + "."):
                sys.modules.pop(name, None)

    def test_bool_parser_does_not_treat_false_string_as_true(self) -> None:
        """常见字符串布尔值按语义解析，未知值使用默认值。"""
        to_bool = self.config.to_bool
        self.assertFalse(to_bool("false", True))
        self.assertFalse(to_bool(" OFF ", True))
        self.assertTrue(to_bool("true", False))
        self.assertTrue(to_bool("1", False))
        self.assertTrue(to_bool(1, False))
        self.assertFalse(to_bool(0, True))
        self.assertTrue(to_bool("unknown", True))
        self.assertFalse(to_bool("unknown", False))

    def test_config_normalizes_values_and_clamps_ranges(self) -> None:
        """手工编辑或旧版配置中的非法值不能穿透到运行时。"""
        plugin_config = self.config.PluginConfig.from_mapping(
            {
                "enabled": "true",
                "only_organize": "false",
                "timeout": "9999",
                "confidence_threshold": "-0.5",
                "prompt": "  自定义提示词  ",
                "notify": "on",
                "notify_success": "0",
                "notify_failure": 1,
            }
        )
        self.assertTrue(plugin_config.enabled)
        self.assertFalse(plugin_config.only_organize)
        self.assertEqual(plugin_config.timeout, 300.0)
        self.assertEqual(plugin_config.confidence_threshold, 0.0)
        self.assertEqual(plugin_config.prompt, "自定义提示词")
        self.assertTrue(plugin_config.notify)
        self.assertFalse(plugin_config.notify_success)
        self.assertTrue(plugin_config.notify_failure)

    def test_empty_and_invalid_config_use_safe_defaults(self) -> None:
        """空配置和无效输入回退到插件默认值。"""
        defaults = self.config.PluginConfig.from_mapping(None).as_dict()
        invalid = self.config.PluginConfig.from_mapping(
            {
                "enabled": "not-a-bool",
                "timeout": "nan",
                "confidence_threshold": "not-a-number",
                "prompt": "   ",
            }
        ).as_dict()
        self.assertEqual(invalid, defaults)
        self.assertFalse(defaults["enabled"])
        self.assertTrue(defaults["only_organize"])
        self.assertEqual(defaults["timeout"], 120.0)
        self.assertEqual(defaults["confidence_threshold"], 0.6)
        self.assertTrue(defaults["notify_success"])

    def test_form_is_grouped_and_contains_all_legacy_models(self) -> None:
        """配置页使用分组卡片，同时保留旧版本的所有 model 键。"""
        form, defaults = self.config.build_form()
        serialized = json.dumps(form, ensure_ascii=False)
        self.assertEqual(form[0]["component"], "VForm")
        cards = [node for node in form[0]["content"] if node.get("component") == "VCard"]
        self.assertEqual(len(cards), 4)
        for model in (
            "enabled",
            "only_organize",
            "timeout",
            "confidence_threshold",
            "notify",
            "notify_success",
            "notify_failure",
            "prompt",
        ):
            self.assertIn(f'"model": "{model}"', serialized)
        self.assertIn("Token", serialized)
        self.assertEqual(defaults, self.config.PluginConfig().as_dict())


if __name__ == "__main__":
    unittest.main()

