# -*- coding: utf-8 -*-
"""各文档类型适配器 + 注册表。统一 read() 返回 {title,kind,text|rows,...}。"""
from .auth import ok


class Docx:
    obj_type = "docx"

    def read(self, client, t):
        r = client.get("/open-apis/docx/v1/documents/%s/raw_content" % t["token"])
        if ok(r):
            return {"title": t.get("title", ""), "kind": "text",
                    "text": (r.get("data") or {}).get("content", "")}
        return {"error": r}

    def schema(self, client, t):
        return {"note": "docx 文档无字段结构；正文用 /read"}


class Doc:  # 旧版 docs
    obj_type = "doc"

    def read(self, client, t):
        r = client.get("/open-apis/doc/v2/%s/raw_content" % t["token"])
        if ok(r):
            return {"title": t.get("title", ""), "kind": "text",
                    "text": (r.get("data") or {}).get("content", "")}
        return {"error": r}


class Bitable:
    obj_type = "bitable"

    def _tables(self, client, t):
        return client.get("/open-apis/bitable/v1/apps/%s/tables" % t["token"], page_size=100)

    def _first_table(self, client, t):
        r = self._tables(client, t)
        items = (r.get("data") or {}).get("items") or [] if ok(r) else []
        return items[0]["table_id"] if items else None

    def read(self, client, t):
        r = self._tables(client, t)
        if not ok(r):
            return {"error": r}
        items = [{"table_id": x.get("table_id"), "name": x.get("name")}
                 for x in (r.get("data") or {}).get("items") or []]
        lines = ["多维表格《%s》共 %d 张表：" % (t.get("title", ""), len(items))]
        for x in items:
            lines.append("  - %s (%s)" % (x["name"], x["table_id"]))
        lines.append("查数据：/bitable/records?url=...&table_id=<id>")
        return {"title": t.get("title", ""), "kind": "meta", "text": "\n".join(lines), "tables": items}

    def schema(self, client, t):
        tid = t.get("table_id") or self._first_table(client, t)
        if not tid:
            return {"error": "该表格没有可用的表"}
        r = client.get("/open-apis/bitable/v1/apps/%s/tables/%s/fields" % (t["token"], tid), page_size=100)
        if not ok(r):
            return {"error": r}
        fields = [{"name": f.get("field_name"), "type": f.get("type")}
                  for f in (r.get("data") or {}).get("items") or []]
        return {"table_id": tid, "fields": fields}

    def records(self, client, t, page_size=100):
        tid = t.get("table_id") or self._first_table(client, t)
        if not tid:
            return {"error": "该表格没有可用的表"}
        r = client.get("/open-apis/bitable/v1/apps/%s/tables/%s/records" % (t["token"], tid),
                       page_size=page_size)
        if not ok(r):
            return {"error": r}
        data = r.get("data") or {}
        return {"table_id": tid, "total": data.get("total"),
                "has_more": data.get("has_more"), "page_token": data.get("page_token"),
                "records": data.get("items") or []}


class Sheet:
    obj_type = "sheet"

    def read(self, client, t):
        r = client.get("/open-apis/sheets/v3/spreadsheets/%s/sheets/query" % t["token"])
        if not ok(r):
            return {"error": r}
        sheets = []
        for s in (r.get("data") or {}).get("sheets") or []:
            gp = s.get("grid_properties") or {}
            sheets.append({"sheet_id": s.get("sheet_id"), "title": s.get("title"),
                           "index": s.get("index"), "rows": gp.get("row_count"),
                           "cols": gp.get("column_count")})
        lines = ["电子表格《%s》共 %d 个 sheet：" % (t.get("title", ""), len(sheets))]
        for s in sheets:
            lines.append("  - %s (%s) %s行×%s列" % (s["title"], s["sheet_id"], s.get("rows"), s.get("cols")))
        lines.append("取值：/sheets/values?url=...&range=<sheet_id>!A1:C10")
        return {"title": t.get("title", ""), "kind": "meta", "text": "\n".join(lines), "sheets": sheets}

    def schema(self, client, t):
        return self.read(client, t)

    def values(self, client, t, range_=None):
        if not range_:
            r = self.read(client, t)
            sheets = r.get("sheets") or []
            if not sheets:
                return {"error": "该表格没有可用的 sheet"}
            range_ = "%s!A1:Z20" % sheets[0]["sheet_id"]
        r = client.get("/open-apis/sheets/v2/spreadsheets/%s/values/%s" % (t["token"], range_))
        if not ok(r):
            return {"error": r}
        return {"range": range_, "valueRange": (r.get("data") or {}).get("valueRange")}


class Generic:
    obj_type = "generic"

    def read(self, client, t):
        return {"title": t.get("title", ""), "kind": "meta",
                "text": "类型 %s 暂只提供元数据；token=%s" % (t.get("obj_type"), t.get("token"))}


ADAPTERS = {"docx": Docx(), "doc": Doc(), "bitable": Bitable(), "sheet": Sheet()}


def get(obj_type):
    return ADAPTERS.get(obj_type, Generic())
