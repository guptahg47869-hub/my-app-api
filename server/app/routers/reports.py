from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session
from sqlalchemy import select, func, and_
from datetime import date
from typing import Optional

from ..db import get_db
from .. import models
from .. import schemas

router = APIRouter(prefix="/reports", tags=["reports"])


@router.get("/transit")
def transit_summary(
    date_from: Optional[date] = Query(None),
    date_to: Optional[date] = Query(None),
    metal: Optional[str] = Query(None),  # exact metal name; pass 'All' or omit for everything
    db: Session = Depends(get_db),
):
    """
    Summarize Trees currently in TRANSIT:
    - group by metal name
    - sum(est_metal_weight), count(*)
    Filters:
      - date_from / date_to (inclusive)
      - metal (exact name); use 'All' or omit for all metals
    """
    t = models.Tree
    m = models.Metal

    q = (
        select(
            m.name.label("metal_name"),
            func.count(t.id).label("count"),
            func.coalesce(func.sum(t.est_metal_weight), 0).label("total_est"),
        )
        .join(m, m.id == t.metal_id)
        .where(t.status == models.TreeStatus.transit)
        .group_by(m.name)
        .order_by(m.name.asc())
    )

    if date_from:
        q = q.where(t.date >= date_from)
    if date_to:
        q = q.where(t.date <= date_to)
    if metal and metal != "All":
        q = q.where(m.name == metal)

    rows = db.execute(q).all()

    data = [
        {
            "metal_name": r.metal_name,
            "count": int(r.count or 0),
            "total_est_metal_weight": float(r.total_est or 0.0),
        }
        for r in rows
    ]
    overall_total = round(sum(d["total_est_metal_weight"] for d in data), 3)

    return {
        "filters": {
            "date_from": date_from.isoformat() if date_from else None,
            "date_to": date_to.isoformat() if date_to else None,
            "metal": metal or "All",
        },
        "rows": data,
        "overall_total": overall_total,
    }

@router.get("/transit/trees")
def transit_trees(
    date_from: Optional[date] = Query(None),
    date_to: Optional[date] = Query(None),
    # metal: str = Query(...),  # exact metal name required for drill-down
    metal: Optional[str] = Query(None),  # exact metal name; pass 'All' or omit for everything
    db: Session = Depends(get_db),
):
    t = models.Tree
    m = models.Metal
    q = (
        select(
            t.id.label("tree_id"),
            t.date, t.tree_no, t.tree_weight, t.est_metal_weight,
            m.name.label("metal_name"),
        )
        .join(m, m.id == t.metal_id)
        .where(t.status == models.TreeStatus.transit)
        .order_by(t.date.desc(), t.tree_no.asc())
    )
    if date_from:
        q = q.where(t.date >= date_from)
    if date_to:
        q = q.where(t.date <= date_to)
    if metal and metal != "All":
        q = q.where(m.name == metal)

    rows = db.execute(q).all()
    return [{
        "tree_id": r.tree_id,
        "date": r.date.isoformat(),
        "tree_no": r.tree_no,
        "metal_name": r.metal_name,
        "tree_weight": float(r.tree_weight) if r.tree_weight is not None else None,
        "est_metal_weight": float(r.est_metal_weight) if r.est_metal_weight is not None else None,
    } for r in rows]


def _f(x):
    return None if x is None else float(x)

def _sum_if_any(parts):
    vals = [p for p in parts if p is not None]
    return None if not vals else float(sum(vals))


@router.get("/scrap_loss/summary")
def scrap_loss_summary(
    date_from: Optional[date] = Query(None),
    date_to: Optional[date] = Query(None),
    metal: Optional[str] = Query(None),
    db: Session = Depends(get_db),
):
    """
    LEFT TABLE: metal-wise summary
    columns:
      - metal_name
      - flask_count
      - total_scrap_loss  (SUM of TOTAL LOSS per flask, computed exactly like flask_search weight_history)
    """
    F = models.Flask
    M = models.Metal
    S = models.Supply
    CMO = models.CastingMetalOut
    C = models.Cutting

    # pull everything we need per-flask (outerjoin for safety)
    q = (
        select(
            F.id.label("flask_id"),
            M.name.label("metal_name"),

            # Supply
            S.metal_supplied_weight.label("supplied_weight"),
            S.casting_in_weight.label("casting_in_weight"),

            # CastingMetalOut
            CMO.casting_out_weight.label("casting_out_weight"),

            # Cutting
            C.before_cut_A.label("cutting_before"),
            C.after_casting_C.label("cutting_usable"),
            C.after_scrap_B.label("cutting_scrap"),
        )
        .join(M, M.id == F.metal_id)
        .outerjoin(S, S.flask_id == F.id)
        .outerjoin(CMO, CMO.flask_id == F.id)
        .outerjoin(C, C.flask_id == F.id)
        .where(F.status == models.Stage.done)
    )

    if date_from:
        q = q.where(F.date >= date_from)
    if date_to:
        q = q.where(F.date <= date_to)
    if metal and metal != "All":
        q = q.where(M.name == metal)

    rows = db.execute(q).all()

    # aggregate in python so the math matches flask_search exactly
    from collections import defaultdict
    counts = defaultdict(int)
    totals = defaultdict(float)

    for r in rows:
        metal_name = r.metal_name
        counts[metal_name] += 1

        supplied_total = _f(r.supplied_weight)
        casting_in_wt  = _f(r.casting_in_weight)
        casting_out_wt = _f(r.casting_out_weight)

        # casting loss = casting_in - casting_out (only if both exist)
        loss_casting = (
            (casting_in_wt - casting_out_wt)
            if (casting_in_wt is not None and casting_out_wt is not None)
            else None
        )

        cutting_before = _f(r.cutting_before)
        cutting_usable = _f(r.cutting_usable)
        cutting_scrap  = _f(r.cutting_scrap)

        # cutting loss = before - (usable + scrap) (only if all exist)
        loss_cutting = (
            (cutting_before - ((cutting_usable or 0.0) + (cutting_scrap or 0.0)))
            if (cutting_before is not None and cutting_usable is not None and cutting_scrap is not None)
            else None
        )

        # transit mp->casting = supplied - casting_in
        transit_mp_casting = (
            (supplied_total - casting_in_wt)
            if (supplied_total is not None and casting_in_wt is not None)
            else None
        )

        # transit casting->cutting = casting_out - cutting_before
        transit_casting_cutting = (
            (casting_out_wt - cutting_before)
            if (casting_out_wt is not None and cutting_before is not None)
            else None
        )

        # total transit loss logic (same as flask_search)
        total_transit_loss = None
        if transit_mp_casting is not None and transit_casting_cutting is not None:
            total_transit_loss = transit_mp_casting + transit_casting_cutting
        elif transit_mp_casting is not None:
            total_transit_loss = transit_mp_casting

        total_loss = _sum_if_any([loss_casting, loss_cutting, total_transit_loss])

        # IMPORTANT: only add to totals if total_loss exists (None means stage not reached / not computable)
        if total_loss is not None:
            totals[metal_name] += float(total_loss)

    # build response
    out = []
    for metal_name in sorted(counts.keys(), key=lambda x: (x or "").lower()):
        out.append({
            "metal_name": metal_name,
            "flask_count": int(counts[metal_name]),
            # return None if there was no computable total loss across flasks
            "total_scrap_loss": None if counts[metal_name] == 0 else float(round(totals.get(metal_name, 0.0), 3)),
        })
    return out

@router.get("/scrap_loss/flasks")
def scrap_loss_flasks(
    date_from: Optional[date] = Query(None),
    date_to: Optional[date] = Query(None),
    # metal: str = Query(...),   # required for drilldown
    metal: Optional[str] = Query(None),

    db: Session = Depends(get_db),
):
    """
    RIGHT TABLE drilldown (per metal), computed EXACTLY like flask_search weight_history.

    Returns per flask:
      - supplied_weight
      - casting_in_weight
      - casting_out_weight
      - casting_loss
      - cutting_before_weight
      - cutting_after_usable_weight
      - cutting_after_scrap_weight
      - cutting_loss
      - transit_loss_mp_casting
      - transit_loss_casting_cutting
      - total_transit_loss
      - total_loss
    """
    F = models.Flask
    M = models.Metal
    S = models.Supply
    CMO = models.CastingMetalOut
    C = models.Cutting

    q = (
        select(
            F.id.label("flask_id"),
            F.date,
            F.flask_no,
            M.name.label("metal_name"),

            # Supply: canonical supplied + casting_in
            S.metal_supplied_weight.label("supplied_weight"),
            S.casting_in_weight.label("casting_in_weight"),

            # Casting metal out: casting_out
            CMO.casting_out_weight.label("casting_out_weight"),

            # Cutting: before/usable/scrap
            C.before_cut_A.label("cutting_before"),
            C.after_casting_C.label("cutting_usable"),
            C.after_scrap_B.label("cutting_scrap"),
        )
        .join(M, M.id == F.metal_id)
        .outerjoin(S, S.flask_id == F.id)
        .outerjoin(CMO, CMO.flask_id == F.id)
        .outerjoin(C, C.flask_id == F.id)
        # .where(M.name == metal)
        .where(F.status == models.Stage.done)
        .order_by(F.date.desc(), F.flask_no.asc())
    )

    # metal filter (skip if metal is None/All)
    if metal and metal != "All":
        q = q.where(M.name == metal)


    if date_from:
        q = q.where(F.date >= date_from)
    if date_to:
        q = q.where(F.date <= date_to)

    rows = db.execute(q).all()
    out = []

    for r in rows:
        supplied_total = _f(r.supplied_weight)
        casting_in_wt  = _f(r.casting_in_weight)     # ✅ from Supply (same as flask_search)
        casting_out_wt = _f(r.casting_out_weight)

        # ✅ casting loss = casting_in - casting_out
        loss_casting = (
            (casting_in_wt - casting_out_wt)
            if (casting_in_wt is not None and casting_out_wt is not None)
            else None
        )

        cutting_before = _f(r.cutting_before)
        cutting_usable = _f(r.cutting_usable)
        cutting_scrap  = _f(r.cutting_scrap)

        # ✅ cutting loss = before - (usable + scrap)
        loss_cutting = (
            (cutting_before - ((cutting_usable or 0.0) + (cutting_scrap or 0.0)))
            if (cutting_before is not None and cutting_usable is not None and cutting_scrap is not None)
            else None
        )

        # ✅ transit mp->casting = supplied - casting_in  (DO NOT use s.transit_loss)
        transit_mp_casting = (
            (supplied_total - casting_in_wt)
            if (supplied_total is not None and casting_in_wt is not None)
            else None
        )

        # ✅ transit casting->cutting = casting_out - cutting_before
        transit_casting_cutting = (
            (casting_out_wt - cutting_before)
            if (casting_out_wt is not None and cutting_before is not None)
            else None
        )

        # ✅ total transit (same as flask_search)
        total_transit_loss = None
        if transit_mp_casting is not None and transit_casting_cutting is not None:
            total_transit_loss = transit_mp_casting + transit_casting_cutting
        elif transit_mp_casting is not None:
            total_transit_loss = transit_mp_casting

        # ✅ total loss = casting + cutting + total_transit (sum of available parts)
        total_loss = _sum_if_any([loss_casting, loss_cutting, total_transit_loss])

        out.append({
            "flask_id": r.flask_id,
            "date": r.date.isoformat() if r.date else None,
            "flask_no": r.flask_no,
            "metal_name": r.metal_name,

            "supplied_weight": supplied_total,
            "casting_in_weight": casting_in_wt,
            "casting_out_weight": casting_out_wt,
            "casting_loss": loss_casting,

            "cutting_before_weight": cutting_before,
            "cutting_after_usable_weight": cutting_usable,
            "cutting_after_scrap_weight": cutting_scrap,
            "cutting_loss": loss_cutting,

            "transit_loss_mp_casting": transit_mp_casting,
            "transit_loss_casting_cutting": transit_casting_cutting,
            "total_transit_loss": total_transit_loss,

            "total_loss": total_loss,
        })

    return out

@router.get("/scrap_loss/offset_summary")
def scrap_offset_summary(
    date_from: Optional[date] = Query(None),
    date_to: Optional[date] = Query(None),
    db: Session = Depends(get_db),
):
    SO = models.ScrapOffset
    q = select(func.coalesce(func.sum(SO.offset), 0)).select_from(SO)
    if date_from:
        q = q.where(SO.date >= date_from)
    if date_to:
        q = q.where(SO.date <= date_to)

    total = db.execute(q).scalar() or 0.0
    return {
        "date_from": date_from.isoformat() if date_from else None,
        "date_to": date_to.isoformat() if date_to else None,
        "total_offset": float(total),
    }


@router.post("/scrap_loss/offset", response_model=schemas.ScrapOffsetOut)
def create_scrap_offset(
    payload: schemas.ScrapOffsetCreate,
    db: Session = Depends(get_db),
):
    row = models.ScrapOffset(
        date=payload.date,
        offset=payload.offset,
        created_by=payload.created_by,
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return row


@router.get("/scrap_loss")
def scrap_loss(
    date_from: Optional[date] = Query(None),
    date_to: Optional[date] = Query(None),
    metal: Optional[str] = Query(None),
    db: Session = Depends(get_db),
):
    c = models.Cutting
    f = models.Flask
    m = models.Metal

    q = (
        select(
            c.id,
            f.date,
            f.flask_no,
            m.name.label("metal_name"),
            c.before_cut_A, c.after_casting_C, c.after_scrap_B, c.loss,
        )
        .join(f, f.id == c.flask_id)
        .join(m, m.id == f.metal_id)
        .where(f.status == models.Stage.done)                      # <-- only confirmed (Recon -> Done)
        .order_by(f.date.desc(), m.name.asc(), f.flask_no.asc())
    )
    if date_from:
        q = q.where(f.date >= date_from)
    if date_to:
        q = q.where(f.date <= date_to)
    if metal and metal != "All":
        q = q.where(m.name == metal)

    rows = db.execute(q).all()
    out = []
    for r in rows:
        out.append({
            "id": r.id,
            "date": r.date.isoformat() if r.date else None,
            "flask_no": r.flask_no,
            "metal_name": r.metal_name,
            "before_cut_A": float(r.before_cut_A) if r.before_cut_A is not None else 0.0,
            "after_casting_C": float(r.after_casting_C) if r.after_casting_C is not None else 0.0,
            "after_scrap_B": float(r.after_scrap_B) if r.after_scrap_B is not None else 0.0,
            "loss": float(r.loss) if r.loss is not None else 0.0,
        })
    return out
