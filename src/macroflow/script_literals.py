"""Read keyword expressions from literal Python action calls."""
from __future__ import annotations

import ast


def literal_keyword_nodes(call: ast.Call) -> dict[str, ast.expr]:
    keywords = {}
    for item in call.keywords:
        if item.arg is not None:
            options = {item.arg: item.value}
        else:
            value = ast.literal_eval(item.value)
            if not isinstance(value, dict) or any(not isinstance(key, str) for key in value):
                raise ValueError("展开的参数须为字符串键的字典。")
            options = {key.value: node for key, node in zip(item.value.keys, item.value.values)}
        if keywords.keys() & options.keys():
            raise ValueError("参数名称不能重复。")
        keywords.update(options)
    return keywords
