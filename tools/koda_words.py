#!/usr/bin/env python3
"""Offline text audit for Koda. Never modifies project source, assets, or input inventories."""
import argparse
import hashlib
import json
import math
import unicodedata
from pathlib import Path
import banned as B

KINDS = {"字幕", "屏幕文字", "封面", "文案"}
COPY = {"封面", "文案"}

def digest(v):
    return hashlib.sha256(json.dumps(v, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()).hexdigest()

def read(path):
    return json.loads(Path(path).read_text(encoding="utf-8-sig"))

def write(path, value):
    Path(path).write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf8")

def inventory(path):
    data = read(path)
    if not isinstance(data, list): raise ValueError("清单必须是 JSON 数组")
    seen = set()
    for row in data:
        if not isinstance(row, dict): raise ValueError("每项必须是对象")
        if not all(isinstance(row.get(k), str) for k in ("id", "类型", "位置", "文字")):
            raise ValueError("每项必须有字符串 id/类型/位置/文字")
        if not row["id"] or row["id"] in seen or row["类型"] not in KINDS or not row["位置"]:
            raise ValueError("唯一 id、合法类型和位置必填")
        seen.add(row["id"])
        if row["类型"] in {"字幕", "屏幕文字"}:
            a,b=row.get("起"),row.get("止")
            if (type(a) not in (int,float) or type(b) not in (int,float) or not math.isfinite(a) or not math.isfinite(b) or a<0 or b<=a):
                raise ValueError("时序文字必须填写实际起止秒数")
    return data

def lexhash(lex):
    # Context guidance changes must invalidate previous approvals, not just matching.
    return digest([lex["hash"], [(e["key"],B.point(e,lex)) for e in lex["entries"]],lex["targets"]])

def item_hits(row, lex):
    # Only a genuinely Latin-letter copy item (plus punctuation/numerals) is exempt.
    # Captions/graphics and numbers-only contact details are still checked.
    if row["类型"] in COPY:
        normalized = unicodedata.normalize("NFKC", row["文字"])
        letters = [c for c in normalized if c.isalpha()]
        if letters and all("LATIN" in unicodedata.name(c, "") for c in letters):
            return []
    return B.find(row["文字"], lex)

def hitkey(row, hit, lh):
    return digest([lh,row["类型"],hit["entry"]["key"],row["文字"]])

def pending(rows, lex):
    lh=lexhash(lex); out={}
    for row in rows:
        for hit in item_hits(row,lex):
            e=hit["entry"]
            if e["level"]=="高": continue
            k=hitkey(row,hit,lh)
            r=out.setdefault(k,{"id":k,"类型":row["类型"],"词":e["word"],"命中":hit["hit"],"严重度":e["level"],"类别":e["cat"],
                  "原句":row["文字"],"判断要点":B.point(e,lex),"删后":B.apply_hits(row["文字"],[(hit["a"],hit["b"])])[0],"位置":[]})
            if row["位置"] not in r["位置"]: r["位置"].append(row["位置"])
    return {"词表指纹":lh,"待复核":list(out.values())}

def decisions(path, lex):
    if not path: return {}
    d=read(path)
    # stale decisions are rejected instead of silently surviving changed lexicon
    if d.get("词表指纹")!=lexhash(lex): raise ValueError("复核词表指纹已过期，重新生成待复核")
    out=d.get("决定",{})
    if not isinstance(out,dict): raise ValueError("决定必须是按待复核 id 索引的对象")
    for k,v in out.items():
        if not isinstance(v,dict) or v.get("决定") not in {"删","留","整条不显示","改"} or not isinstance(v.get("理由"),str) or not v["理由"].strip():
            raise ValueError(f"非法复核记录：{k}")
    return out

def audit(rows, lex, review, fallback=False):
    lh=lexhash(lex); result=[]
    for row in rows:
        txt=row["文字"]; hits=item_hits(row,lex); local={}; detail=[]
        iscopy=row["类型"] in COPY
        for h in hits:
            e=h["entry"]; key=hitkey(row,h,lh); d=review.get(key)
            if e["level"]=="高":
                action="改" if iscopy else "删"; why="必改（高）" if iscopy else "必删（高）"
            elif d is not None:
                action=d["决定"]; allowed={"改","留"} if iscopy else ({"删","留","整条不显示"} if row["类型"]=="字幕" else {"删","留"})
                if action not in allowed: raise ValueError(f"不适用于该类文字的复核决定：{row['id']}")
                why="复核："+d["理由"]
                if not iscopy: local[B.rkey(e,txt)]={"决定":action,"理由":d["理由"],"模型":"人工"}
            else:
                action=("改" if iscopy else "删") if e["level"]=="中" else "留"
                why="未复核·默认"+action+"（"+e["level"]+"）"
            detail.append({"词":e["word"],"命中":h["hit"],"类别":e["cat"],"严重度":e["level"],"决定":action,"依据":why,"复核id":key if e["level"]!="高" else None,
                           **({"建议":d["建议"]} if d and "建议" in d and iscopy and action=="改" else {})})
        if iscopy:
            new=txt; required=any(h["决定"]=="改" for h in detail); blank=False
        else:
            new,blank,_=B.clean_text(txt,local,lex)
            required=row["类型"]=="屏幕文字" and blank  # empty graphic requires visual check, never remove whole component
        unreviewed=sum(x["依据"].startswith("未复核") for x in detail)
        status="待复核" if unreviewed and not fallback else ("需改写" if required and iscopy else "需图层检查" if required else "待应用" if new!=txt else "保留")
        result.append({**row,"发布文字":new,"整条不显示":blank and row["类型"]=="字幕","状态":status,"命中":detail,"未复核":unreviewed})
    return {"词表指纹":lh,"清单指纹":digest(rows),"词条数":len(lex["entries"]),"自定义词条":lex["mine"],"目标平台":lex["targets"],
            "允许默认判断":fallback,"命中":sum(len(r["命中"]) for r in result),"未复核":sum(r["未复核"] for r in result),"明细":result}

def verify(original, actual, lex, review, fallback=False):
    plan=audit(original,lex,review,fallback); have={r["id"]:r for r in actual}; errors=[]; warnings=[]
    old={r["id"]:r for r in original}
    for r in plan["明细"]:
        v=have.get(r["id"])
        if v is None: errors.append(f"缺失显示清单项：{r['id']}"); continue
        if any(v.get(k)!=r.get(k) for k in ("类型","位置","起","止")):
            errors.append(f"身份、位置或时码发生变化：{r['id']}")
        if r["状态"]=="待复核": errors.append(f"尚未复核：{r['id']}")
        if r["未复核"]: warnings.append(f"按默认判定、尚未上下文复核：{r['id']}")
        if r["类型"] not in COPY and v["文字"]!=r["发布文字"]:
            errors.append(f"实际显示文字不符计划：{r['id']}")
        if r["类型"] in COPY and r["状态"]=="需改写" and v["文字"]==r["文字"]:
            errors.append(f"封面/发布文案仍未改写：{r['id']}")
        if r["类型"] in COPY:
            candidate=audit([v],lex,review,fallback)["明细"][0]
            if candidate["状态"] in {"待复核","需改写"}:
                errors.append(f"封面/发布文案仍有风险命中：{r['id']}")
            elif candidate["未复核"]: warnings.append(f"新文案仍有未复核低风险项：{r['id']}")
        else:
            # Detect new matches created by joining surrounding characters after a deletion.
            # Only original reviewed KEEP terms are permitted to survive exact deterministic plan.
            allowed={B.norm(h["词"]) for h in r["命中"] if h["决定"]=="留"}
            for h in B.find(v["文字"],lex):
                e=h["entry"]
                if e["level"]=="高" or e["key"] not in allowed:
                    errors.append(f"清洗后仍有新风险命中 {h['hit']}：{r['id']}")
    for v in actual:
        if v["id"] not in old: errors.append(f"新增显示文字未纳入原清单：{v['id']}")
    return {"词表指纹":lexhash(lex),"原清单指纹":digest(original),"实际清单指纹":digest(actual),
            "错误":errors,"提醒":warnings,"通过":not errors,
            "范围":"仅核对所提供的显示文字清单，不证明实际画面覆盖、时码锚点、A-roll或音轨未改；必须原生预览和人工核对。"}

def report_md(report):
    def cell(s): return str(s).replace("|","\\|").replace("\n"," / ")
    L=["# 限流词检查报告",f"- 词条 {report['词条数']}，自定义 {report['自定义词条']}，词表指纹 `{report['词表指纹']}`","- 仅项目自定义风险词检测；不是平台官方审核或播放量保证。",f"- 命中 {report['命中']} 处；未上下文复核 {report['未复核']} 处；允许默认判断：{report['允许默认判断']}","- 原话、口播、剪点不动；只处理发布显示文字。","","|类型|位置 / 时间|原句|计划发布文字或改写要求|命中及依据|状态|","|---|---|---|---|---|---|"]
    for r in report["明细"]:
        if not r["命中"]: continue
        w=r["位置"]+(f" {r['起']}–{r['止']}s" if "起" in r else "")
        new="（整条不显示）" if r["整条不显示"] else ("（需改写并复查）" if r["状态"]=="需改写" else r["发布文字"])
        h="；".join(f"{x['命中']}·{x['类别']}·{x['严重度']}：{x['决定']}（{x['依据']}）" for x in r["命中"])
        L.append("|"+"|".join(cell(x) for x in [r["类型"],w,r["文字"],new,h,r["状态"]])+"|")
    return "\n".join(L)+"\n"

def main():
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--words",type=Path,default=B.WORDS,help="词表 JSON；同目录两个主人 txt 自动合并")
    sub=ap.add_subparsers(dest="command",required=True)
    sub.add_parser("prompt")
    p=sub.add_parser("scan"); p.add_argument("input"); p.add_argument("output")
    p=sub.add_parser("plan"); p.add_argument("input"); p.add_argument("output"); p.add_argument("--review"); p.add_argument("--fallback",action="store_true"); p.add_argument("--report-md")
    p=sub.add_parser("verify"); p.add_argument("input"); p.add_argument("actual"); p.add_argument("output"); p.add_argument("--review"); p.add_argument("--fallback",action="store_true")
    a=ap.parse_args()
    missing=[str(p) for p in (a.words,*B.owner_files(a.words)) if not p.is_file()]
    if missing: raise ValueError("完整三份词表缺失："+"；".join(missing))
    lex=B.load(a.words)
    if a.command=="prompt": print(B.prompt_block(lex)); return 0
    # refuse overwriting any inputs (including paths that alias via symlink)
    inputs=[Path(a.input).resolve(),Path(a.words).resolve(),*(p.resolve() for p in B.owner_files(a.words))]
    for name in ("actual","review"):
        v=getattr(a,name,None)
        if v: inputs.append(Path(v).resolve())
    outputs=[Path(a.output).resolve()]
    if getattr(a,"report_md",None): outputs.append(Path(a.report_md).resolve())
    if len(set(outputs))!=len(outputs) or any(p in inputs for p in outputs): raise ValueError("拒绝覆盖输入、词表或相互覆盖报告")
    rows=inventory(a.input)
    if a.command=="scan": write(a.output,pending(rows,lex)); return 0
    dec=decisions(getattr(a,"review",None),lex)
    if a.command=="plan":
        r=audit(rows,lex,dec,a.fallback); write(a.output,r)
        if a.report_md: Path(a.report_md).write_text(report_md(r),encoding="utf8")
        return 1 if any(x["状态"]=="待复核" for x in r["明细"]) else 0
    r=verify(rows,inventory(a.actual),lex,dec,a.fallback); write(a.output,r)
    return 0 if r["通过"] else 1

if __name__=="__main__":
    try: raise SystemExit(main())
    except (OSError,ValueError,KeyError,TypeError) as e:
        print(f"ERROR: {e}",file=__import__("sys").stderr); raise SystemExit(2)
