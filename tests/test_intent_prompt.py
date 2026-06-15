from __future__ import annotations

# test_intent_prompt.py
# 原有测试大量依赖已删除的 plan_route / load_domain_context / resolve_params / load_profiles
# (非 domain_first 路径)，随架构简化一并移除。
# domain_first 路径下 intent 由 _domain_intent() 直接从 domain yaml 构造，无需 LLM，
# 相关逻辑已由 test_param_resolver.py 和 test_repair_loop.py 覆盖。

import unittest


class IntentPlannerPlaceholder(unittest.TestCase):
    def test_placeholder(self) -> None:
        """占位：原 LLM intent planner 测试随非 domain_first 路径一并移除。"""
        pass


if __name__ == "__main__":
    unittest.main()
