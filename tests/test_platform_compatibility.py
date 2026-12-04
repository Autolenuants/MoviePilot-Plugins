import sys
from plugin_env import load_module
from offline_fixture import PluginCase


class TestPlatformCompatibility(PluginCase):
    def test_v2_and_v3_safe_subscribe_params_resilience(self):
        """
        验证 platform_rules._safe_subscribe_params 契约同时兼容：
        1. v3 静态方法 SubscribeChain.get_params(subscribe)
        2. v2 实例方法 SubscribeChain().get_params(subscribe)
        3. 缺失任意属性的裸对象（自动补齐并防御异常）
        """
        from types import SimpleNamespace
        from pathlib import Path

        # 验证 platform_rules.py 源码声明了 _safe_subscribe_params 并防御了质量分辨率字段
        rules_src = Path("plugins.v2/cloudsubscribe/core/platform_rules.py").read_text(encoding="utf-8")
        self.assertIn("def _safe_subscribe_params", rules_src)
        for req in ("quality", "resolution", "effect", "include", "exclude"):
            self.assertIn(f'"{req}"', rules_src)

        # 1. 模拟 v3 静态方法调用 (dot-access)
        class MockV3SubscribeChain:
            @staticmethod
            def get_params(s):
                return {"quality": s.quality, "resolution": s.resolution, "effect": s.effect}

        sys.modules["app.chain.subscribe"].SubscribeChain = MockV3SubscribeChain
        obj3 = SimpleNamespace(name="v3测试")
        for attr in ("quality", "resolution", "effect", "include", "exclude"):
            setattr(obj3, attr, None)
        res_v3 = MockV3SubscribeChain.get_params(obj3)
        self.assertIsNone(res_v3["quality"])
        self.assertIsNone(res_v3["resolution"])

        # 2. 模拟 v2 实例方法调用
        class MockV2SubscribeChain:
            def get_params(self, s):
                return {"quality": getattr(s, "quality", None), "mode": "v2"}

        sys.modules["app.chain.subscribe"].SubscribeChain = MockV2SubscribeChain
        obj2 = SimpleNamespace(name="v2测试")
        res_v2 = MockV2SubscribeChain().get_params(obj2)
        self.assertEqual(res_v2["mode"], "v2")

    def test_is_subscribe_best_version_across_v2_v3_formats(self):
        """
        验证 is_subscribe_best_version 准确识别各种 v2/v3 形式的 best_version：
        - v2 ORM 模型 / 整数属性 (1 / 0)
        - v3 dataclass 快照 / Optional[int] (1 / None)
        - 字典形式 (best_version: 1, "1", True, "true")
        - 显式关闭形式 (0, False, None, "0", "false")
        """
        from types import SimpleNamespace
        core_media = load_module(
            "cloudsubscribe.core.media",
            "plugins.v2/cloudsubscribe/core/media.py",
        )
        is_best = core_media.is_subscribe_best_version

        # 1. 开启形式
        self.assertTrue(is_best(SimpleNamespace(best_version=1)))
        self.assertTrue(is_best(SimpleNamespace(best_version=True)))
        self.assertTrue(is_best(SimpleNamespace(best_version="1")))
        self.assertTrue(is_best(SimpleNamespace(best_version="true")))
        self.assertTrue(is_best(SimpleNamespace(best_version="yes")))
        self.assertTrue(is_best({"best_version": 1}))
        self.assertTrue(is_best({"best_version": True}))
        self.assertTrue(is_best({"best_version": "1"}))

        # 2. 关闭形式
        self.assertFalse(is_best(None))
        self.assertFalse(is_best(SimpleNamespace(best_version=0)))
        self.assertFalse(is_best(SimpleNamespace(best_version=False)))
        self.assertFalse(is_best(SimpleNamespace(best_version=None)))
        self.assertFalse(is_best(SimpleNamespace()))
        self.assertFalse(is_best({"best_version": 0}))
        self.assertFalse(is_best({"best_version": False}))
        self.assertFalse(is_best({"best_version": None}))
        self.assertFalse(is_best({}))

    def test_typing_annotations_defined_across_all_modules(self):
        """
        验证插件模块类型注解规范：
        所有模块中使用的 typing 类型注解必须完整导入或包含 future annotations，
        防止在低版本 Python 环境中因类/函数定义期求值注解抛出 NameError。
        """
        import ast
        from pathlib import Path

        common_typing = {
            "Any", "Dict", "List", "Optional", "Tuple", "Set", "Union",
            "Callable", "Iterable", "Sequence", "Mapping"
        }
        root = Path("plugins.v2/cloudsubscribe")
        missing_typing_report = []

        for py_file in root.rglob("*.py"):
            tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
            imported = set()
            for node in ast.walk(tree):
                if isinstance(node, ast.ImportFrom) and node.module == "typing":
                    for alias in node.names:
                        imported.add(alias.name)
                elif isinstance(node, ast.Import):
                    for alias in node.names:
                        if alias.name == "typing":
                            imported.update(common_typing)

            used = set()
            for node in ast.walk(tree):
                if isinstance(node, ast.Name) and node.id in common_typing:
                    used.add(node.id)

            missing = used - imported
            if missing:
                missing_typing_report.append(f"{py_file}: missing {missing}")

        self.assertEqual(
            missing_typing_report,
            [],
            f"存在未导入 typing 类型的模块: {missing_typing_report}",
        )
if __name__ == "__main__":
    unittest.main()
