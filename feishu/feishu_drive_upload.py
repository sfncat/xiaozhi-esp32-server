#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""把本地 markdown 简报上传到飞书云文档文件夹，并「同名只保留最新一期」。

流程：鉴权 → 删掉文件夹里同名旧件(docx 与 .md) → 上传 .md → 导入转 docx → 删掉中转 .md。
仅用标准库。

用法：
  feishu_drive_upload.py --md <本地.md> --folder <folder_token> --name <云文档名(不含扩展)> \
      [--env-file <凭据env>] [--keep 1]
输出：一行 JSON {ok,name,token,url,deleted:[...],import:"docx"|"file"}
"""
import sys
import os
import json
import time
import uuid
import argparse
import urllib.request
import urllib.error

BASE = "https://open.feishu.cn"


def load_env(p):
    d = {}
    if p and os.path.exists(p):
        for line in open(p):
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                d[k.strip()] = v.strip().strip('"').strip("'")
    return d


def tenant_token(env_file):
    e = load_env(env_file)
    if not e.get("FEISHU_APP_ID") or not e.get("FEISHU_APP_SECRET"):
        raise SystemExit("env 缺少 FEISHU_APP_ID / FEISHU_APP_SECRET: %s" % env_file)
    body = json.dumps({"app_id": e["FEISHU_APP_ID"], "app_secret": e["FEISHU_APP_SECRET"]}).encode()
    req = urllib.request.Request(BASE + "/open-apis/auth/v3/tenant_access_token/internal",
                                 data=body, headers={"Content-Type": "application/json"})
    r = json.loads(urllib.request.urlopen(req, timeout=15).read())
    if r.get("code") != 0:
        raise SystemExit("取 token 失败: %s" % r)
    return r["tenant_access_token"]


def api(method, path, token, body=None, ctype="application/json"):
    data = json.dumps(body).encode() if (body is not None and ctype == "application/json") else body
    h = {"Authorization": "Bearer " + token}
    if data is not None:
        h["Content-Type"] = ctype
    req = urllib.request.Request(BASE + path, data=data, method=method, headers=h)
    try:
        return json.loads(urllib.request.urlopen(req, timeout=60).read())
    except urllib.error.HTTPError as ex:
        try:
            return json.loads(ex.read())
        except Exception:
            return {"code": -1, "msg": "HTTP %s" % ex.code}


def list_folder(token, folder):
    out, pt = [], None
    while True:
        p = "/open-apis/drive/v1/files?folder_token=%s&page_size=200" % folder
        if pt:
            p += "&page_token=" + pt
        r = api("GET", p, token)
        d = r.get("data") or {}
        out += d.get("files") or []
        if d.get("has_more") and d.get("page_token"):
            pt = d["page_token"]
        else:
            break
    return out


def upload_all(token, folder, name, data, content_type="text/markdown"):
    b = "----b" + uuid.uuid4().hex

    def fld(k, v):
        return ('--%s\r\nContent-Disposition: form-data; name="%s"\r\n\r\n%s\r\n' % (b, k, v)).encode()

    body = b"".join([fld("file_name", name), fld("parent_type", "explorer"),
                     fld("parent_node", folder), fld("size", str(len(data)))])
    body += ('--%s\r\nContent-Disposition: form-data; name="file"; filename="%s"\r\n'
             'Content-Type: %s\r\n\r\n' % (b, name, content_type)).encode() + data + b"\r\n"
    body += ("--%s--\r\n" % b).encode()
    return api("POST", "/open-apis/drive/v1/files/upload_all", token, body,
               "multipart/form-data; boundary=%s" % b)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--md", required=True)
    ap.add_argument("--folder", required=True)
    ap.add_argument("--name", required=True, help="云文档标题(不含扩展名)")
    ap.add_argument("--env-file", default="/home/kali/.hermes/.env")
    ap.add_argument("--keep", type=int, default=1, help="1=删同名旧件只留最新")
    a = ap.parse_args()

    token = tenant_token(a.env_file)
    data = open(a.md, "rb").read()
    deleted, notes = [], []

    # 1) 去重：删掉同名旧件（docx 名=name；中转 .md 名=name.md）
    if a.keep:
        for f in list_folder(token, a.folder):
            fn = f.get("name", "")
            if fn == a.name or fn == a.name + ".md":
                rr = api("DELETE", "/open-apis/drive/v1/files/%s?type=%s" % (f["token"], f.get("type")), token)
                deleted.append({"name": fn, "type": f.get("type"), "code": rr.get("code")})

    # 2) 上传原始 md（作为中转）
    up = upload_all(token, a.folder, a.name + ".md", data)
    ft = (up.get("data") or {}).get("file_token")
    if up.get("code") != 0 or not ft:
        print(json.dumps({"ok": False, "stage": "upload", "msg": up}, ensure_ascii=False))
        sys.exit(1)

    # 3) 导入转 docx（md -> docx），放进同一文件夹
    im = api("POST", "/open-apis/drive/v1/import_tasks", token,
             {"file_extension": "md", "file_token": ft, "type": "docx",
              "file_name": a.name, "point": {"mount_type": 1, "mount_key": a.folder}})
    ticket = (im.get("data") or {}).get("ticket")
    doc_token = doc_url = None
    if im.get("code") == 0 and ticket:
        for _ in range(30):
            time.sleep(1)
            st = api("GET", "/open-apis/drive/v1/import_tasks/%s?ticket=%s" % (ticket, ticket), token)
            res = ((st.get("data") or {}).get("result")) or {}
            if res.get("token"):
                doc_token, doc_url = res.get("token"), res.get("url")
                break

    if doc_token:
        # 4) 删中转 md，只留 docx
        api("DELETE", "/open-apis/drive/v1/files/%s?type=file" % ft, token)
        print(json.dumps({"ok": True, "name": a.name, "type": "docx", "token": doc_token,
                          "url": doc_url, "deleted": deleted}, ensure_ascii=False))
    else:
        notes.append("import 未就绪，保留原 .md 文件")
        print(json.dumps({"ok": True, "name": a.name + ".md", "type": "file", "token": ft,
                          "deleted": deleted, "note": "; ".join(notes), "import": im}, ensure_ascii=False))


if __name__ == "__main__":
    main()
