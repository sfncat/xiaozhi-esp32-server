# -*- coding: utf-8 -*-
"""飞书 URL → 规范化目标 {obj_type, token, table_id, view_id, sheet_id}；wiki 间接解析；metas 校验。"""
import re
from urllib.parse import urlparse, parse_qs

# URL 路径段 -> 规范 obj_type
_SEG2TYPE = {
    "docx": "docx", "docs": "doc", "doc": "doc",
    "wiki": "wiki", "base": "bitable", "bitable": "bitable",
    "sheets": "sheet", "sheet": "sheet",
    "file": "file", "files": "file",
    "mindnote": "mindnote", "mindnotes": "mindnote",
    "minutes": "minutes", "slides": "slides",
}
_URL_RE = re.compile(r"/(docx|docs|wiki|base|bitable|sheets|sheet|files|file|mindnotes|mindnote|minutes|slides)/([A-Za-z0-9]+)")

# wiki 直接返回的目标类型（obj_type）映射到我们的规范名
_WIKI_OBJ2TYPE = {
    "doc": "doc", "docx": "docx", "sheet": "sheet", "bitable": "bitable",
    "mindnote": "mindnote", "file": "file", "slides": "slides", "minutes": "minutes",
}


def parse(url):
    """解析飞书链接为 base target（不含 wiki 间接解析）。失败返回 None。"""
    if not url:
        return None
    m = _URL_RE.search(url)
    if not m:
        return None
    seg, token = m.group(1), m.group(2)
    obj_type = _SEG2TYPE.get(seg)
    q = parse_qs(urlparse(url).query)
    return {
        "obj_type": obj_type,
        "token": token,
        "table_id": (q.get("table") or [None])[0],
        "view_id": (q.get("view") or [None])[0],
        "sheet_id": (q.get("sheet") or [None])[0],
        "raw_url": url,
    }


def resolve(client, target):
    """若是 wiki，则解析 node → 真实对象；并尽量补 title。返回增强后的 target。"""
    t = dict(target)
    if t.get("obj_type") == "wiki":
        r = client.get("/open-apis/wiki/v2/spaces/get_node", token=t["token"], obj_type="wiki")
        if not (isinstance(r, dict) and r.get("code") == 0):
            raise RuntimeError("wiki 解析失败(缺 wiki:space:read 权限?): %s" % r)
        node = (r.get("data") or {}).get("node") or {}
        real_obj = _WIKI_OBJ2TYPE.get(node.get("obj_type"), node.get("obj_type"))
        t.update({
            "obj_type": real_obj,
            "token": node.get("obj_token"),
            "title": node.get("title"),
            "space_id": node.get("space_id"),
            "wiki_node_token": target["token"],
        })
    # 补 title（best-effort，失败不阻断）
    if not t.get("title"):
        try:
            r = client.post("/open-apis/drive/v1/metas/batch_query",
                            {"request_docs": [{"doc_token": t["token"], "doc_type": _metas_type(t["obj_type"])}],
                             "with_url": True})
            meta = ((r or {}).get("data") or {}).get("metas") or []
            if meta:
                t["title"] = meta[0].get("title")
                t.setdefault("url", meta[0].get("url"))
        except Exception:
            pass
    return t


def _metas_type(obj_type):
    return {"doc": "doc", "docx": "docx", "sheet": "sheet", "bitable": "bitable",
            "file": "file", "mindnote": "mindnote", "slides": "slides",
            "minutes": "minutes"}.get(obj_type, obj_type)
