# server/app/routers/flask_search.py
from __future__ import annotations

from datetime import date
from typing import Any, Dict, List, Optional
from collections import defaultdict

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..db import get_db
from .. import models

import os
from pathlib import Path

import boto3 # type: ignore

S3_BUCKET = os.getenv("S3_BUCKET")
S3_REGION = os.getenv("S3_REGION")
S3_PUBLIC = (os.getenv("S3_PUBLIC", "false").lower() == "true")
S3_PRESIGN_EXPIRE = int(os.getenv("S3_PRESIGN_EXPIRE", "3600") or 3600)


router = APIRouter(prefix="/search", tags=["flask_search"])


def _stage_order_value(stage: str) -> int:
    order = {
        "transit": 0,
        "metal_prep": 1,
        "casting_metal_in": 2,
        "casting": 3,
        "quenching": 4,
        "casting_metal_out": 5,
        "cutting": 6,
        "reconciliation": 7,
        "job_bag_supply": 8,
        "done": 9,
    }
    return order.get(stage, 99)


def _stage_label(stage: str) -> str:
    labels = {
        "transit": "Transit",
        "metal_prep": "Metal Prep",
        "casting_metal_in": "Casting Metal In",
        "casting": "Casting",
        "quenching": "Quenching",
        "casting_metal_out": "Casting Metal Out",
        "cutting": "Cutting",
        "reconciliation": "Reconciliation",
        "job_bag_supply": "Job Bag Supply",
        "done": "Done",
    }
    return labels.get(stage, stage)


def _get_bags_for_flask(db: Session, flask_id: int, tree_id: int | None) -> list[str]:
    FlaskBags = getattr(models, "flask_bags", None)
    TreeBags = getattr(models, "tree_bags", None)
    Bag, BAG_COL = _bag_model_and_col(models)

    if Bag is None or BAG_COL is None:
        return []

    bag_by_flask: list[str] = []
    bag_by_tree: list[str] = []

    if FlaskBags is not None:
        fb_stmt = (
            select(BAG_COL)
            .select_from(FlaskBags.join(Bag, Bag.id == FlaskBags.c.bag_id))
            .where(FlaskBags.c.flask_id == flask_id)
            .order_by(BAG_COL.asc())
        )
        bag_by_flask = [str(x[0]) for x in db.execute(fb_stmt).all() if x and x[0]]

    if tree_id is not None and TreeBags is not None:
        tb_stmt = (
            select(BAG_COL)
            .select_from(TreeBags.join(Bag, Bag.id == TreeBags.c.bag_id))
            .where(TreeBags.c.tree_id == tree_id)
            .order_by(BAG_COL.asc())
        )
        bag_by_tree = [str(x[0]) for x in db.execute(tb_stmt).all() if x and x[0]]

    # de-dupe preserving order
    seen = set()
    out: list[str] = []
    for b in (bag_by_flask + bag_by_tree):
        if b not in seen:
            seen.add(b)
            out.append(b)
    return out


def _get_bags_for_tree(db: Session, tree_id: int) -> list[str]:
    TreeBags = getattr(models, "tree_bags", None)
    Bag, BAG_COL = _bag_model_and_col(models)

    if TreeBags is None or Bag is None or BAG_COL is None:
        return []

    tb_stmt = (
        select(BAG_COL)
        .select_from(TreeBags.join(Bag, Bag.id == TreeBags.c.bag_id))
        .where(TreeBags.c.tree_id == tree_id)
        .order_by(BAG_COL.asc())
    )
    bags = [str(x[0]) for x in db.execute(tb_stmt).all() if x and x[0]]

    seen = set()
    out: list[str] = []
    for b in bags:
        if b not in seen:
            seen.add(b)
            out.append(b)
    return out


def _bag_model_and_col(models_module):
    Bag = getattr(models_module, "Bag", None) or getattr(models_module, "BagNo", None)
    if Bag is None:
        return None, None
    if hasattr(Bag, "bag_no"):
        return Bag, Bag.bag_no
    if hasattr(Bag, "number"):
        return Bag, Bag.number
    if hasattr(Bag, "name"):
        return Bag, Bag.name
    return Bag, None


import mimetypes
from urllib.parse import quote

def _s3_url_from_key(key: str | None) -> str | None:
    if not key or not S3_BUCKET or not S3_REGION:
        return None
    
    ctype = mimetypes.guess_type(key)[0] or "image/jpeg"

    if S3_PUBLIC:
        return f"https://{S3_BUCKET}.s3.{S3_REGION}.amazonaws.com/{key}"

        # base = f"https://{S3_BUCKET}.s3.{S3_REGION}.amazonaws.com/{key}"
        # return f"{base}?response-content-disposition=inline&response-content-type={quote(ctype)}"
    

    try:
        s3 = boto3.client("s3", region_name=S3_REGION)
        return s3.generate_presigned_url(
            "get_object",
            Params={"Bucket": S3_BUCKET, 
                    "Key": key,
                    "ResponseContentDisposition": "inline",
                    "ResponseContentType": ctype,},
            ExpiresIn=S3_PRESIGN_EXPIRE,
        )
    except Exception:
        return None

@router.get("/flasks")
def search_flasks(
    db: Session = Depends(get_db),
    stage: Optional[str] = Query(
        "active",
        description="active (=not done), or one of: transit, metal_prep, casting_metal_in, casting, quenching, casting_metal_out, cutting, reconciliation, job_bag_supply, done; use 'all' to disable stage filter",
    ),
    date_from: Optional[date] = None,
    date_to: Optional[date] = None,
    metal: Optional[str] = None,
    q: Optional[str] = Query(None, description="search by flask_no / tree_no / bag number"),
) -> List[Dict[str, Any]]:
    F, T, M, W = models.Flask, models.Tree, models.Metal, models.WaxingEntry

    # -------------------- FLASKS --------------------
    f_rows: List[Any] = []
    if stage != "transit":  # <- transit is trees-only; skip querying flasks
        f_stmt = (
            select(
                F.id.label("flask_id"),
                F.tree_id,
                F.date,
                F.flask_no,
                F.status.label("stage"),
                M.name.label("metal_name"),
                T.tree_no.label("tree_no"),
                W.metal_weight.label("metal_weight"),
                T.photo_path.label("photo_path"),
            )
            .join(M, M.id == F.metal_id)
            .outerjoin(T, T.id == F.tree_id)
            .join(W, W.flask_id == F.id)
        )

        if stage and stage not in ("all", ""):
            if stage == "active":
                f_stmt = f_stmt.where(F.status != models.Stage.done)
            else:
                # only real flask stages should be coerced to enum
                try:
                    stage_enum = models.Stage(stage)
                except ValueError:
                    raise HTTPException(status_code=400, detail=f"Unknown stage '{stage}'")
                f_stmt = f_stmt.where(F.status == stage_enum)

        if date_from:
            f_stmt = f_stmt.where(F.date >= date_from)
        if date_to:
            f_stmt = f_stmt.where(F.date <= date_to)
        if metal:
            f_stmt = f_stmt.where(M.name == metal)

        f_rows = db.execute(f_stmt).all()

    # -------------------- TREES without a flask (TRANSIT) --------------------
    t_rows: List[Any] = []
    if stage in (None, "", "all", "active", "transit"):
        sub = select(F.id).where(F.tree_id == T.id, F.status != models.Stage.done).exists()
        t_stmt = (
            select(
                T.id.label("tree_id"),
                T.date,
                T.tree_no,
                T.flask_no.label("flask_no"),
                M.name.label("metal_name"),
                T.est_metal_weight.label("metal_weight"),
                T.photo_path.label("photo_path"), 
            )
            .join(M, M.id == T.metal_id)
            .where(T.status == models.TreeStatus.transit)
            .where(~sub)
        )
        if date_from:
            t_stmt = t_stmt.where(T.date >= date_from)
        if date_to:
            t_stmt = t_stmt.where(T.date <= date_to)
        if metal:
            t_stmt = t_stmt.where(M.name == metal)

        t_rows = db.execute(t_stmt).all()

    # -------------------- BAG NUMBERS --------------------
    FlaskBags = getattr(models, "flask_bags", None)
    TreeBags = getattr(models, "tree_bags", None)
    Bag, BAG_COL = _bag_model_and_col(models)

    bag_by_flask = defaultdict(list)
    bag_by_tree = defaultdict(list)

    if Bag is not None and BAG_COL is not None:
        flask_ids = [r.flask_id for r in f_rows]
        if FlaskBags is not None and flask_ids:
            fb_stmt = (
                select(FlaskBags.c.flask_id, BAG_COL)
                .select_from(FlaskBags.join(Bag, Bag.id == FlaskBags.c.bag_id))
                .where(FlaskBags.c.flask_id.in_(flask_ids))
                .order_by(BAG_COL.asc())
            )
            for fid, bag_text in db.execute(fb_stmt):
                if bag_text:
                    bag_by_flask[fid].append(str(bag_text))

        tree_ids = set()
        tree_ids.update([r.tree_id for r in f_rows if getattr(r, "tree_id", None) is not None])
        tree_ids.update([getattr(r, "tree_id", None) for r in t_rows if getattr(r, "tree_id", None) is not None])
        tree_ids.update([getattr(r, "tree_id", None) for r in t_rows])

        if TreeBags is not None and tree_ids:
            tb_stmt = (
                select(TreeBags.c.tree_id, BAG_COL)
                .select_from(TreeBags.join(Bag, Bag.id == TreeBags.c.bag_id))
                .where(TreeBags.c.tree_id.in_(list(tree_ids)))
                .order_by(BAG_COL.asc())
            )
            for tid, bag_text in db.execute(tb_stmt):
                if bag_text:
                    bag_by_tree[tid].append(str(bag_text))

    # -------------------- Build unified results --------------------
    results: List[Dict[str, Any]] = []

    for r in f_rows:
        seen, bags = set(), []
        for btxt in bag_by_flask.get(r.flask_id, []):
            if btxt not in seen:
                seen.add(btxt); bags.append(btxt)
        if getattr(r, "tree_id", None) is not None:
            for btxt in bag_by_tree.get(r.tree_id, []):
                if btxt not in seen:
                    seen.add(btxt); bags.append(btxt)

        photo_url = _s3_url_from_key(getattr(r, "photo_path", None))

        # print("Flask Photo URL:", photo_url)

        results.append(
            {
                "id": r.flask_id,
                "kind": "flask",
                "stage": r.stage.value if hasattr(r.stage, "value") else str(r.stage),
                "date": r.date.isoformat() if r.date else None,
                "metal_name": r.metal_name,
                "flask_no": r.flask_no,
                "tree_no": r.tree_no,
                "metal_weight": float(r.metal_weight or 0.0),
                "bag_nos": bags,
                "bag_nos_text": ", ".join(bags),
                "photo_url": photo_url,
            }
        )


    for r in t_rows:
        bags = bag_by_tree.get(r.tree_id, [])

        photo_url = _s3_url_from_key(getattr(r, "photo_path", None))
        # print("Tree Photo URL:", photo_url)

        results.append(
            {
                "id": f"tree-{r.tree_id}",
                "kind": "tree",
                "stage": "transit",
                "date": r.date.isoformat() if r.date else None,
                "metal_name": r.metal_name,
                "flask_no": getattr(r, "flask_no", None),
                "tree_no": r.tree_no,
                "metal_weight": None if not float(r.metal_weight or 0.0) else float(r.metal_weight),
                "bag_nos": bags,
                "bag_nos_text": ", ".join(bags),
                "photo_url": photo_url,
            }
        )

    if q:
        s = q.strip().lower()
        def _hit(row: Dict[str, Any]) -> bool:
            return any([
                (row.get("flask_no") or "").lower().find(s) >= 0,
                (row.get("tree_no") or "").lower().find(s) >= 0,
                any((b.lower().find(s) >= 0) for b in row.get("bag_nos") or []),
            ])
        results = [r for r in results if _hit(r)]

    results.sort(
        key=lambda r: (
            _stage_order_value(str(r.get("stage"))),
            r.get("date") or "",
            (r.get("metal_name") or "").lower(),
            str(r.get("flask_no") or ""),
        )
    )
    return results


@router.get("/flasks/export")
def export_flasks_csv(
    db: Session = Depends(get_db),
    stage: Optional[str] = "active",
    date_from: Optional[date] = None,
    date_to: Optional[date] = None,
    metal: Optional[str] = None,
    q: Optional[str] = None,
):
    rows = search_flasks(db=db, stage=stage, date_from=date_from, date_to=date_to, metal=metal, q=q)
    import csv
    from io import StringIO
    from fastapi.responses import StreamingResponse

    buf = StringIO()
    writer = csv.DictWriter(
        buf,
        fieldnames=["date", "stage", "metal_name", "flask_no", "tree_no", "metal_weight", "bag_nos_text"],
        extrasaction="ignore",
    )
    writer.writeheader()
    for r in rows:
        writer.writerow(
            {
                "date": r.get("date") or "",
                "stage": r.get("stage") or "",
                "metal_name": r.get("metal_name") or "",
                "flask_no": r.get("flask_no") or "",
                "tree_no": r.get("tree_no") or "",
                "metal_weight": r.get("metal_weight") if r.get("metal_weight") is not None else "",
                "bag_nos_text": ", ".join(r.get("bag_nos") or []),
            }
        )
    buf.seek(0)
    return StreamingResponse(
        iter([buf.getvalue()]),
        media_type="text/csv",
        headers={"Content-Disposition": 'attachment; filename="flask_search.csv"'},
    )


# server/app/routers/flask_search.py

from sqlalchemy import select
from fastapi import HTTPException

# @router.get("/flasks/{flask_id}/weight_history")
# def flask_weight_history(flask_id: int, db: Session = Depends(get_db)) -> Dict[str, Any]:
#     F = models.Flask

#     f = db.execute(select(F).where(F.id == flask_id)).scalar_one_or_none()
#     if not f:
#         raise HTTPException(status_code=404, detail="Flask not found")

#     # ------------------------
#     # WaxingEntry (gasket/tree/required)
#     # ------------------------
#     W = models.WaxingEntry
#     w = db.execute(select(W).where(W.flask_id == flask_id)).scalar_one_or_none()

#     gasket_wt = float(getattr(w, "gasket_weight", 0) or 0.0) if w else 0.0
#     tree_wt   = float(getattr(w, "tree_weight", 0) or 0.0) if w else 0.0
#     total_wt  = gasket_wt + tree_wt

#     required_metal = float(getattr(w, "metal_weight", 0) or 0.0) if w else 0.0

#     # ------------------------
#     # Supply (casting metal in / supplied total)
#     # ------------------------
#     S = models.Supply
#     sup = db.execute(select(S).where(S.flask_id == flask_id)).scalar_one_or_none()

#     supplied_total = 0.0
#     if sup:
#         scrap = float(getattr(sup, "scrap_supplied", 0) or 0.0)
#         fine  = float(getattr(sup, "fine_24k_supplied", 0) or 0.0)
#         alloy = float(getattr(sup, "alloy_supplied", 0) or 0.0)
#         fresh = float(getattr(sup, "fresh_supplied", 0) or 0.0)
#         if fresh:
#             supplied_total = scrap + fresh
#         else:
#             supplied_total = scrap + fine + alloy
#         # supplied_total = scrap + fine + alloy + fresh

#     # ------------------------
#     # Casting Metal Out (casting in/out + loss)
#     # ------------------------
#     CMO = models.CastingMetalOut
#     cmo = db.execute(select(CMO).where(CMO.flask_id == flask_id)).scalar_one_or_none()

#     casting_in_wt  = float(getattr(cmo, "casting_in_weight", 0) or 0.0) if cmo else 0.0
#     casting_out_wt = float(getattr(cmo, "casting_out_weight", 0) or 0.0) if cmo else 0.0

#     loss_casting = casting_in_wt - casting_out_wt if (casting_in_wt or casting_out_wt) else 0.0

#     # ------------------------
#     # Cutting
#     # ------------------------
#     C = models.Cutting
#     cut = db.execute(select(C).where(C.flask_id == flask_id)).scalar_one_or_none()

#     cutting_before = float(getattr(cut, "before_cut_A", 0) or 0.0) if cut else 0.0
#     cutting_scrap  = float(getattr(cut, "after_scrap_B", 0) or 0.0) if cut else 0.0
#     cutting_usable = float(getattr(cut, "after_casting_C", 0) or 0.0) if cut else 0.0

#     loss_cutting = cutting_before - (cutting_usable + cutting_scrap) if cutting_before else 0.0
#     total_loss = loss_casting + loss_cutting

#     metal_name = None
#     try:
#         metal_name = f.metal.name if f.metal else None
#     except Exception:
#         metal_name = None

#     return {
#         "flask_id": flask_id,
#         "flask_no": f.flask_no,
#         "metal_name": metal_name,

#         # 1)
#         "gasket_weight": round(gasket_wt, 3),
#         "total_weight": round(total_wt, 3),
#         "tree_weight": round(tree_wt, 3),

#         # 2)
#         "required_metal_weight": round(required_metal, 3),

#         # 3) supplied total from Supply table
#         "supplied_weight": round(supplied_total, 3),

#         # 4) casting in (captured at casting metal out time)
#         "casting_in_weight": round(casting_in_wt, 3),

#         # 5)
#         "casting_out_weight": round(casting_out_wt, 3),

#         # 6/7/8)
#         "cutting_before_weight": round(cutting_before, 3),
#         "cutting_after_usable_weight": round(cutting_usable, 3),
#         "cutting_after_scrap_weight": round(cutting_scrap, 3),

#         # 9/10/11)
#         "loss_in_casting": round(loss_casting, 3),
#         "loss_in_cutting": round(loss_cutting, 3),
#         "total_loss": round(total_loss, 3),
#     }

@router.get("/flasks/{flask_id}/weight_history")
def flask_weight_history(flask_id: int, db: Session = Depends(get_db)) -> Dict[str, Any]:
    F = models.Flask

    f = db.execute(select(F).where(F.id == flask_id)).scalar_one_or_none()
    if not f:
        raise HTTPException(status_code=404, detail="Flask not found")

    stage = f.status.value if hasattr(f.status, "value") else str(f.status)
    stage_label = _stage_label(stage)

    # ------------------------
    # WaxingEntry (gasket/tree/required)
    # ------------------------
    W = models.WaxingEntry
    w = db.execute(select(W).where(W.flask_id == flask_id)).scalar_one_or_none()

    gasket_wt = float(getattr(w, "gasket_weight", 0) or 0.0) if w else None
    tree_wt   = float(getattr(w, "tree_weight", 0) or 0.0) if w else None
    total_wt  = (float(gasket_wt) + float(tree_wt)) if (gasket_wt is not None and tree_wt is not None) else None

    required_metal = float(getattr(w, "metal_weight", 0) or 0.0) if w else None

    # ------------------------
    # Supply (casting metal in / supplied total)
    # ------------------------
    S = models.Supply
    sup = db.execute(select(S).where(S.flask_id == flask_id)).scalar_one_or_none()

    supplied_total: float | None = None
    if sup:
        # NEW canonical field (preferred)
        msw = getattr(sup, "metal_supplied_weight", None)
        if msw is not None:
            supplied_total = float(msw or 0.0)
        else:
            # BACKWARD COMPAT fallback (older DBs)
            scrap = float(getattr(sup, "scrap_supplied", 0) or 0.0)
            fine  = float(getattr(sup, "fine_24k_supplied", 0) or 0.0)
            alloy = float(getattr(sup, "alloy_supplied", 0) or 0.0)
            fresh = float(getattr(sup, "fresh_supplied", 0) or 0.0)
            supplied_total = (scrap + fresh) if fresh else (scrap + fine + alloy)
            # keep your “either scrap+fresh OR scrap+fine+alloy” behavior
            supplied_total = (scrap + fresh) if fresh else (scrap + fine + alloy)

    # ------------------------
    # Casting Metal Out (casting in/out + loss)
    # ------------------------
    CMO = models.CastingMetalOut
    cmo = db.execute(select(CMO).where(CMO.flask_id == flask_id)).scalar_one_or_none()

    # casting_in_wt: float | None  = float(getattr(cmo, "casting_in_weight", 0) or 0.0) if cmo else None

    casting_in_wt: float | None = None
    if sup:
        ci = getattr(sup, "casting_in_weight", None)
        casting_in_wt = float(ci or 0.0) if ci is not None else None

    casting_out_wt: float | None = float(getattr(cmo, "casting_out_weight", 0) or 0.0) if cmo else None
    loss_casting: float | None = (
        (casting_in_wt - casting_out_wt)
        if (casting_in_wt is not None and casting_out_wt is not None)
        else None
    )

    # ------------------------
    # Cutting
    # ------------------------
    C = models.Cutting
    cut = db.execute(select(C).where(C.flask_id == flask_id)).scalar_one_or_none()

    cutting_before: float | None = float(getattr(cut, "before_cut_A", 0) or 0.0) if cut else None
    cutting_scrap: float | None  = float(getattr(cut, "after_scrap_B", 0) or 0.0) if cut else None
    cutting_usable: float | None = float(getattr(cut, "after_casting_C", 0) or 0.0) if cut else None

    loss_cutting: float | None = (
        (cutting_before - ((cutting_usable or 0.0) + (cutting_scrap or 0.0)))
        if (cutting_before is not None and cutting_usable is not None and cutting_scrap is not None)
        else None
    )

    # ------------------------
    # Transit loss (two legs)
    # ------------------------
    transit_mp_casting: float | None = (
        (supplied_total - casting_in_wt)
        if (supplied_total is not None and casting_in_wt is not None)
        else None
    )

    transit_casting_cutting: float | None = (
        (casting_out_wt - cutting_before)
        if (casting_out_wt is not None and cutting_before is not None)
        else None
    )

    total_transit_loss: float | None = None
    if transit_mp_casting is not None and transit_casting_cutting is not None:
        total_transit_loss = transit_mp_casting + transit_casting_cutting
    elif transit_mp_casting is not None:
        total_transit_loss = transit_mp_casting


    parts: list[float] = []
    if loss_casting is not None:
        parts.append(loss_casting)
    if loss_cutting is not None:
        parts.append(loss_cutting)
    if total_transit_loss is not None:
        parts.append(total_transit_loss)

    total_loss: float | None = sum(parts) if parts else None

    metal_name = None
    try:
        metal_name = f.metal.name if f.metal else None
    except Exception:
        metal_name = None

    bags = _get_bags_for_flask(db, flask_id=f.id, tree_id=getattr(f, "tree_id", None))

    def r3(x: float | None) -> float | None:
        return round(x, 3) if x is not None else None

    return {
        "kind": "flask",
        "flask_id": flask_id,
        "flask_no": f.flask_no,
        "metal_name": metal_name,
        "date": f.date.isoformat() if f.date else None,
        "stage": stage,
        "stage_label": stage_label,
        "bag_nos": bags,

        "gasket_weight": r3(gasket_wt),
        "total_weight": r3(total_wt),
        "tree_weight": r3(tree_wt),

        "required_metal_weight": r3(required_metal),
        "supplied_weight": r3(supplied_total),

        "casting_in_weight": r3(casting_in_wt),
        "casting_out_weight": r3(casting_out_wt),
        "loss_in_casting": r3(loss_casting),

        "cutting_before_weight": r3(cutting_before),
        "cutting_after_usable_weight": r3(cutting_usable),
        "cutting_after_scrap_weight": r3(cutting_scrap),
        "loss_in_cutting": r3(loss_cutting),

        "transit_loss_mp_casting": r3(transit_mp_casting),
        "transit_loss_casting_cutting": r3(transit_casting_cutting),
        "total_transit_loss": r3(total_transit_loss),

        "total_loss": r3(total_loss),
    }


# @router.get("/trees/{tree_id}/weight_history")
# def tree_weight_history(tree_id: int, db: Session = Depends(get_db)) -> Dict[str, Any]:
#     T = models.Tree
#     M = models.Metal

#     t = db.execute(
#         select(T, M.name.label("metal_name"))
#         .join(M, M.id == T.metal_id)
#         .where(T.id == tree_id)
#     ).first()

#     if not t:
#         raise HTTPException(status_code=404, detail="Tree not found")

#     tree, metal_name = t[0], t[1]

#     # transit trees do not have waxing/supply/casting/cutting yet.
#     # so we show what we know:
#     # - tree weight fields are not gasket/total yet; we only have est_metal_weight.
#     est_metal = float(getattr(tree, "est_metal_weight", 0) or 0.0)

#     return {
#         "tree_id": tree_id,
#         "tree_no": tree.tree_no,
#         "metal_name": metal_name,

#         # For transit: we don't have gasket/total; show tree weight as N/A (or 0)
#         "gasket_weight": None,
#         "total_weight": None,
#         "tree_weight": None,

#         # required metal is not known until waxing/flask exists; but est metal is available
#         "required_metal_weight": None,

#         # you asked for it to show even in transit: show estimated as "supplied" placeholder if you want
#         "supplied_weight": None,
#         "casting_in_weight": None,
#         "casting_out_weight": None,

#         "cutting_before_weight": None,
#         "cutting_after_usable_weight": None,
#         "cutting_after_scrap_weight": None,

#         "loss_in_casting": None,
#         "loss_in_cutting": None,
#         "total_loss": None,

#         # helpful extra field for transit trees
#         "est_metal_weight": round(est_metal, 3),
#     }

@router.get("/trees/{tree_id}/weight_history")
def tree_weight_history(tree_id: int, db: Session = Depends(get_db)) -> Dict[str, Any]:
    T = models.Tree
    M = models.Metal

    t = db.execute(
        select(T, M.name.label("metal_name"))
        .join(M, M.id == T.metal_id)
        .where(T.id == tree_id)
    ).first()

    if not t:
        raise HTTPException(status_code=404, detail="Tree not found")

    tree, metal_name = t[0], t[1]
    bags = _get_bags_for_tree(db, tree_id=tree_id)

    est_metal = float(getattr(tree, "est_metal_weight", 0) or 0.0)

    def r3(x):
        return round(float(x), 3) if x is not None else None

    gasket_wt = getattr(tree, "gasket_weight", None)
    total_wt  = getattr(tree, "total_weight", None)
    tree_wt   = getattr(tree, "tree_weight", None)

    # required metal weight in Transit should be the estimated metal weight
    # required_metal = getattr(tree, "est_metal_weight", None)
    required_metal = None

    return {
        "kind": "tree",
        "tree_id": tree_id,
        "tree_no": tree.tree_no,
        "flask_no": tree.flask_no,
        "metal_name": metal_name,
        "date": tree.date.isoformat() if tree.date else None,
        "stage": "transit",
        "stage_label": _stage_label("transit"),
        "bag_nos": bags,

        "gasket_weight": r3(gasket_wt),
        "total_weight": r3(total_wt),
        "tree_weight": r3(tree_wt),

        "required_metal_weight": r3(required_metal),
        "supplied_weight": None,

        "casting_in_weight": None,
        "casting_out_weight": None,
        "loss_in_casting": None,

        "cutting_before_weight": None,
        "cutting_after_usable_weight": None,
        "cutting_after_scrap_weight": None,
        "loss_in_cutting": None,

        "total_loss": None,

        "est_metal_weight": round(est_metal, 3),
    }


from pydantic import BaseModel

class BagUpdatePayload(BaseModel):
    bag_nos: list[str] = []


def _bag_text_attr(models_module):
    """Return the attribute name on Bag model that stores the bag text."""
    Bag = getattr(models_module, "Bag", None) or getattr(models_module, "BagNo", None)
    if Bag is None:
        return None, None
    if hasattr(Bag, "bag_no"):
        return Bag, "bag_no"
    if hasattr(Bag, "number"):
        return Bag, "number"
    if hasattr(Bag, "name"):
        return Bag, "name"
    return Bag, None


def _normalize_bags(bags: list[str]) -> list[str]:
    out: list[str] = []
    seen = set()
    for b in bags or []:
        b2 = (b or "").strip()
        if not b2:
            continue
        # Optional: enforce uppercase
        b2 = b2.upper()
        if b2 not in seen:
            seen.add(b2)
            out.append(b2)
    return out


def _get_or_create_bag_ids(db: Session, bag_texts: list[str]) -> list[int]:
    Bag, attr = _bag_text_attr(models)
    if Bag is None or attr is None:
        raise HTTPException(status_code=500, detail="Bag model not configured (no bag text column found)")

    bag_ids: list[int] = []

    for txt in bag_texts:
        # SELECT existing
        stmt = select(Bag).where(getattr(Bag, attr) == txt)
        existing = db.execute(stmt).scalar_one_or_none()
        if existing:
            bag_ids.append(existing.id)
            continue

        # CREATE new
        new_bag = Bag()
        setattr(new_bag, attr, txt)
        db.add(new_bag)
        db.flush()  # get id
        bag_ids.append(new_bag.id)

    return bag_ids


@router.put("/flasks/{flask_id}/bags")
def update_flask_bags(flask_id: int, payload: BagUpdatePayload, db: Session = Depends(get_db)) -> Dict[str, Any]:
    F = models.Flask
    f = db.execute(select(F).where(F.id == flask_id)).scalar_one_or_none()
    if not f:
        raise HTTPException(status_code=404, detail="Flask not found")

    FlaskBags = getattr(models, "flask_bags", None)
    if FlaskBags is None:
        raise HTTPException(status_code=500, detail="flask_bags association table not found in models")

    bag_texts = _normalize_bags(payload.bag_nos)
    bag_ids = _get_or_create_bag_ids(db, bag_texts)

    # Replace mapping rows
    db.execute(FlaskBags.delete().where(FlaskBags.c.flask_id == flask_id))
    for bid in bag_ids:
        db.execute(FlaskBags.insert().values(flask_id=flask_id, bag_id=bid))

    # ALSO sync tree bags if this flask is linked to a tree.
    # Because your UI displays flask bags as (flask_bags + tree_bags),
    # removing a bag should remove it from tree_bags too, otherwise it "comes back".
    if getattr(f, "tree_id", None) is not None:
        TreeBags = getattr(models, "tree_bags", None)
        if TreeBags is not None:
            db.execute(TreeBags.delete().where(TreeBags.c.tree_id == f.tree_id))
            for bid in bag_ids:
                db.execute(TreeBags.insert().values(tree_id=f.tree_id, bag_id=bid))


    db.commit()

    # Return updated list (consistent ordering)
    return {"bag_nos": bag_texts}


@router.put("/trees/{tree_id}/bags")
def update_tree_bags(tree_id: int, payload: BagUpdatePayload, db: Session = Depends(get_db)) -> Dict[str, Any]:
    T = models.Tree
    t = db.execute(select(T).where(T.id == tree_id)).scalar_one_or_none()
    if not t:
        raise HTTPException(status_code=404, detail="Tree not found")

    TreeBags = getattr(models, "tree_bags", None)
    if TreeBags is None:
        raise HTTPException(status_code=500, detail="tree_bags association table not found in models")

    bag_texts = _normalize_bags(payload.bag_nos)
    bag_ids = _get_or_create_bag_ids(db, bag_texts)

    # Replace mapping rows
    db.execute(TreeBags.delete().where(TreeBags.c.tree_id == tree_id))
    for bid in bag_ids:
        db.execute(TreeBags.insert().values(tree_id=tree_id, bag_id=bid))

    db.commit()

    return {"bag_nos": bag_texts}
