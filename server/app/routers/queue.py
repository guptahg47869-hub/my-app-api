# server/app/routers/queue.py
from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session
from sqlalchemy import select
from datetime import datetime, timezone, date

from ..db import get_db
from .. import models

router = APIRouter(prefix="/queue", tags=["queue"])

@router.get("/transit", name="Transit Queue")
def transit_queue(
    date_from: date | None = Query(None),
    date_to: date | None = Query(None),
    tree_no: str | None = Query(None),
    metal: str | None = Query(None),  # exact metal name
    db: Session = Depends(get_db),
):
    t = models.Tree
    m = models.Metal

    q = (
        select(
            t.id.label("tree_id"),
            t.date,
            t.tree_no,
            t.flask_no,
            # NEW: include gasket/total
            # t.gasket_weight,
            # t.total_weight,
            # t.tree_weight,
            # t.est_metal_weight,
            m.name.label("metal_name"),
        )
        .join(m, m.id == t.metal_id)
        .where(t.status == models.TreeStatus.transit)
    )

    if date_from:
        q = q.where(t.date >= date_from)
    if date_to:
        q = q.where(t.date <= date_to)
    if tree_no:
        q = q.where(t.tree_no.ilike(f"%{tree_no}%"))
    if metal:
        q = q.where(m.name == metal)

    q = q.order_by(t.date.desc(), m.name.asc(), t.tree_no.asc())
    rows = db.execute(q).all()

    return [
        {
            "tree_id": r.tree_id,
            "date": r.date.isoformat(),
            "tree_no": r.tree_no,
            "flask_no": r.flask_no,
            "metal_name": r.metal_name,
            # # NEW: surface to UI for autofill (may be None)
            # "gasket_weight": float(r.gasket_weight) if r.gasket_weight is not None else None,
            # "total_weight":  float(r.total_weight)  if r.total_weight  is not None else None,
            # # existing
            # "tree_weight": float(r.tree_weight),
            # "est_metal_weight": float(r.est_metal_weight),
        }
        for r in rows
    ]

@router.get("/metal_prep")
def metal_prep_queue(
    db: Session = Depends(get_db),
    date_from: date | None = None,
    date_to: date | None = None,
    metal: str | None = None,
    q: str | None = Query(None, description="search by flask_no OR tree_no"),
):
    f = models.Flask
    m = models.Metal
    w = models.WaxingEntry
    t = models.Tree

    stmt = (
        select(
            f.id.label("flask_id"),                      # ⬅ ensure this key exists
            f.date,
            f.flask_no,
            t.tree_no.label("tree_no"),                  # ⬅ include tree_no
            m.name.label("metal_name"),
            w.metal_weight.label("required_metal_weight"),
        )
        .join(m, m.id == f.metal_id)
        .join(w, w.flask_id == f.id)
        .outerjoin(t, t.id == f.tree_id)                # ⬅ join to Tree
        .where(f.status == models.Stage.metal_prep)
        .order_by(f.date.desc(), m.name.asc(), f.flask_no.asc())
    )

    if date_from:
        stmt = stmt.where(f.date >= date_from)
    if date_to:
        stmt = stmt.where(f.date <= date_to)
    if metal:
        stmt = stmt.where(m.name == metal)
    if q:                                               # ⬅ search by flask OR tree
        like = f"%{q}%"
        stmt = stmt.where((f.flask_no.ilike(like)) | (t.tree_no.ilike(like)))

    rows = db.execute(stmt).all()
    return [{
        "flask_id": r.flask_id,                         # ⬅ returned to UI
        "date": r.date.isoformat() if r.date else None,
        "flask_no": r.flask_no,
        "tree_no": r.tree_no,                           # ⬅ returned to UI
        "metal_name": r.metal_name,
        "required_metal_weight": float(r.required_metal_weight or 0.0),
    } for r in rows]


# @router.get("/casting_metal_in")
# def casting_metal_in_queue(
#     db: Session = Depends(get_db),
#     date_from: date | None = None,
#     date_to: date | None = None,
#     metal: str | None = None,
#     q: str | None = Query(None, description="search by flask_no OR tree_no"),
# ):
#     f = models.Flask
#     m = models.Metal
#     t = models.Tree
#     w = models.WaxingEntry
#     mp = models.MetalPrep

#     stmt = (
#         select(
#             f.id.label("id"),
#             f.date,
#             f.flask_no,
#             t.tree_no.label("tree_no"),
#             m.name.label("metal_name"),
#             w.metal_weight.label("required_metal_weight"),

#             # ✅ THIS is the key fix
#             # mp.prepared.label("prepared"),

#             # planned values from metal prep (for prepared flasks)
#             mp.scrap_planned,
#             mp.fine_24k_planned,
#             mp.alloy_planned,
#             mp.pure_planned,
#         )
#         .join(m, m.id == f.metal_id)
#         .join(w, w.flask_id == f.id)
#         .join(mp, mp.flask_id == f.id)      # ← critical join
#         .outerjoin(t, t.id == f.tree_id)
#         .where(f.status == models.Stage.casting_metal_in)
#         .order_by(f.date.desc(), m.name.asc(), f.flask_no.asc())
#     )

#     if date_from:
#         stmt = stmt.where(f.date >= date_from)
#     if date_to:
#         stmt = stmt.where(f.date <= date_to)
#     if metal:
#         stmt = stmt.where(m.name == metal)
#     if q:
#         like = f"%{q}%"
#         stmt = stmt.where((f.flask_no.ilike(like)) | (t.tree_no.ilike(like)))

#     rows = db.execute(stmt).all()

#     out = []
#     for r in rows:
#         out.append({
#             "id": r.id,
#             "date": r.date.isoformat() if r.date else None,
#             "flask_no": r.flask_no,
#             "tree_no": r.tree_no,
#             "metal_name": r.metal_name,

#             # required metal (from Waxing)
#             "metal_weight": float(r.required_metal_weight or 0.0),

#             # ✅ THIS is what the UI uses to split queues
#             # "prepared": bool(r.prepared),

#             # planned values (used only if prepared=True)
#             "prepped": {
#                 "scrap_planned": float(r.scrap_planned or 0.0),
#                 "fine_24k_planned": float(r.fine_24k_planned or 0.0),
#                 "alloy_planned": float(r.alloy_planned or 0.0),
#                 "pure_planned": float(r.pure_planned or 0.0),
#             } if r.prepared else None,
#         })

#     return out

@router.get("/casting_metal_in")
def casting_metal_in_queue(
    db: Session = Depends(get_db),
    date_from: date | None = None,
    date_to: date | None = None,
    metal: str | None = None,
    q: str | None = Query(None, description="search by flask_no OR tree_no"),
):
    f = models.Flask
    m = models.Metal
    t = models.Tree
    w = models.WaxingEntry
    mp = models.MetalPrep

    stmt = (
        select(
            f.id.label("id"),
            f.date,
            f.flask_no,
            t.tree_no.label("tree_no"),
            m.name.label("metal_name"),
            w.metal_weight.label("required_metal_weight"),

            # planned values from metal prep
            mp.scrap_planned,
            mp.fine_24k_planned,
            mp.alloy_planned,
            mp.pure_planned,
        )
        .join(m, m.id == f.metal_id)
        .join(w, w.flask_id == f.id)
        .join(mp, mp.flask_id == f.id)      # ← ensures metal prep exists
        .outerjoin(t, t.id == f.tree_id)
        .where(f.status == models.Stage.casting_metal_in)
        .order_by(f.date.desc(), m.name.asc(), f.flask_no.asc())
    )

    if date_from:
        stmt = stmt.where(f.date >= date_from)
    if date_to:
        stmt = stmt.where(f.date <= date_to)
    if metal:
        stmt = stmt.where(m.name == metal)
    if q:
        like = f"%{q}%"
        stmt = stmt.where((f.flask_no.ilike(like)) | (t.tree_no.ilike(like)))

    rows = db.execute(stmt).all()

    out = []
    for r in rows:
        scrap = float(r.scrap_planned or 0.0)
        fine  = float(r.fine_24k_planned or 0.0)
        alloy = float(r.alloy_planned or 0.0)
        pure  = float(r.pure_planned or 0.0)

        # ✅ planned_total for easy UI autofill
        # Gold: scrap + fine + alloy
        # Pure-only metals: scrap + pure
        # (We can infer from values: pure-only will have pure>0 and fine/alloy=0)
        if (pure > 0) and (fine == 0) and (alloy == 0):
            planned_total = round(scrap + pure, 3)
        else:
            planned_total = round(scrap + fine + alloy, 3)

        out.append({
            "id": r.id,
            "date": r.date.isoformat() if r.date else None,
            "flask_no": r.flask_no,
            "tree_no": r.tree_no,
            "metal_name": r.metal_name,

            # required metal (from Waxing)
            "metal_weight": float(r.required_metal_weight or 0.0),

            # ✅ ALWAYS include plan values
            "prepped": {
                "scrap_planned": scrap,
                "fine_24k_planned": fine,
                "alloy_planned": alloy,
                "pure_planned": pure,
            },

            # ✅ NEW helper field for UI
            "planned_total": planned_total,
        })

    return out

@router.get("/reconciliation")
def reconciliation_queue(
    db: Session = Depends(get_db),
    date_from: date | None = None,
    date_to: date | None = None,
    metal: str | None = None,
    q: str | None = Query(None, description="search by flask_no OR tree_no"),
):
    f = models.Flask
    m = models.Metal
    t = models.Tree
    r = models.Reconciliation
    s = models.Supply
    cmo = models.CastingMetalOut


    stmt = (
        select(
            f.id.label("flask_id"),
            f.date,
            f.flask_no,
            t.tree_no.label("tree_no"),
            m.name.label("metal_name"),

            s.metal_supplied_weight,
            s.casting_in_weight,
            cmo.casting_out_weight,

            r.supplied_weight,
            r.before_cut_weight,
            r.after_cast_weight,
            r.after_scrap_weight,
            r.loss_total,
        )
        .join(m, m.id == f.metal_id)
        .outerjoin(t, t.id == f.tree_id)
        .join(r, r.flask_id == f.id)
        .outerjoin(s, s.flask_id == f.id)
        .outerjoin(cmo, cmo.flask_id == f.id)        
        .where(f.status == models.Stage.reconciliation)
        .order_by(f.date.desc(), m.name.asc(), f.flask_no.asc())
    )

    if date_from:
        stmt = stmt.where(f.date >= date_from)
    if date_to:
        stmt = stmt.where(f.date <= date_to)
    if metal:
        stmt = stmt.where(m.name == metal)
    if q:
        like = f"%{q}%"
        stmt = stmt.where((f.flask_no.ilike(like)) | (t.tree_no.ilike(like)))

    rows = db.execute(stmt).all()
    return [
        {
            "flask_id": r.flask_id,
            "date": r.date.isoformat() if r.date else None,
            "flask_no": r.flask_no,
            "tree_no": r.tree_no,
            "metal_name": r.metal_name,
            "supplied_weight": float(r.supplied_weight or 0.0),
            "metal_supplied_weight": float(r.metal_supplied_weight or 0.0),
            "casting_in_weight": float(r.casting_in_weight or 0.0),
            "casting_out_weight": float(r.casting_out_weight or 0.0),
            "before_cut_weight": float(r.before_cut_weight or 0.0),
            "after_cast_weight": float(r.after_cast_weight or 0.0),
            "after_scrap_weight": float(r.after_scrap_weight or 0.0),
            "loss_total": float(r.loss_total or 0.0),
        }
        for r in rows
    ]


@router.get("/casting_metal_out")
def casting_metal_out_queue(
    db: Session = Depends(get_db),
    date_from: date | None = None,
    date_to: date | None = None,
    metal: str | None = None,
    q: str | None = Query(None, description="search by flask_no OR tree_no"),
):
    f = models.Flask
    m = models.Metal
    t = models.Tree
    s = models.Supply

    stmt = (
        select(
            f.id.label("flask_id"),
            f.date,
            f.flask_no,
            t.tree_no.label("tree_no"),
            m.name.label("metal_name"),
            s.casting_in_weight,
            # s.scrap_supplied,
            # s.fine_24k_supplied,
            # s.alloy_supplied,
        )
        .join(m, m.id == f.metal_id)
        .outerjoin(t, t.id == f.tree_id)
        .join(s, s.flask_id == f.id)
        .where(f.status == models.Stage.casting_metal_out)
        .order_by(f.date.desc(), m.name.asc(), f.flask_no.asc())
    )

    if date_from:
        stmt = stmt.where(f.date >= date_from)
    if date_to:
        stmt = stmt.where(f.date <= date_to)
    if metal:
        stmt = stmt.where(m.name == metal)
    if q:
        like = f"%{q}%"
        stmt = stmt.where((f.flask_no.ilike(like)) | (t.tree_no.ilike(like)))

    rows = db.execute(stmt).all()
    out = []
    for r in rows:
        # casting_in = (
        #     float(r.scrap_supplied or 0)
        #     + float(r.fine_24k_supplied or 0)
        #     + float(r.alloy_supplied or 0)
        # )
        casting_in = float(r.casting_in_weight or 0.0)

        out.append({
            "flask_id": r.flask_id,
            "date": r.date.isoformat() if r.date else None,
            "flask_no": r.flask_no,
            "tree_no": r.tree_no,
            "metal_name": r.metal_name,
            "casting_in_weight": round(casting_in, 3),
        })
    return out


# from sqlalchemy import select
# from sqlalchemy.orm import Session
# from fastapi import Depends, Query
# from datetime import date

@router.get("/cutting", name="Cutting Queue")
def cutting_queue(
    db: Session = Depends(get_db),
    date_from: date | None = None,
    date_to: date | None = None,
    metal: str | None = None,
    q: str | None = Query(None, description="search by flask_no OR tree_no"),
):
    f = models.Flask
    m = models.Metal
    t = models.Tree
    w = models.WaxingEntry
    s = models.Supply
    cmo = models.CastingMetalOut

    stmt = (
        select(
            f.id.label("id"),
            f.date.label("date"),
            f.flask_no.label("flask_no"),
            t.tree_no.label("tree_no"),
            m.name.label("metal_name"),

            # required metal (from Waxing)
            w.metal_weight.label("required_metal_weight"),

            # casting-in from Casting Metal In (Supply table)
            # s.scrap_supplied,
            # getattr(s, "fine_24k_supplied", None),
            # getattr(s, "pure_supplied", None),
            # s.alloy_supplied,

            # casting-in totals from Supply (new model)
            s.casting_in_weight.label("casting_in_weight"),
            s.metal_supplied_weight.label("metal_supplied_weight"),

            # casting-out from Casting Metal Out stage
            cmo.casting_out_weight.label("casting_out_weight"),
        )
        .join(m, m.id == f.metal_id)
        .outerjoin(t, t.id == f.tree_id)
        .join(w, w.flask_id == f.id)
        .outerjoin(s, s.flask_id == f.id)
        .outerjoin(cmo, cmo.flask_id == f.id)
        .where(f.status == models.Stage.cutting)
        .order_by(f.date.desc(), m.name.asc(), f.flask_no.asc())
    )

    if date_from:
        stmt = stmt.where(f.date >= date_from)
    if date_to:
        stmt = stmt.where(f.date <= date_to)
    if metal:
        stmt = stmt.where(m.name == metal)
    if q:
        like = f"%{q}%"
        stmt = stmt.where((f.flask_no.ilike(like)) | (t.tree_no.ilike(like)))

    rows = db.execute(stmt).all()

    out = []
    for r in rows:
        # # compute casting_in total from Supply row
        # scrap = float(r.scrap_supplied or 0.0)

        # fine_24k = getattr(r, "fine_24k_supplied", None)
        # pure = getattr(r, "pure_supplied", None)
        # fine_or_pure = float((fine_24k if fine_24k is not None else pure) or 0.0)

        # alloy = float(r.alloy_supplied or 0.0)
        # casting_in = round(scrap + fine_or_pure + alloy, 3) if (scrap or fine_or_pure or alloy) else None

        # NEW: casting-in comes directly from Supply
        casting_in = float(getattr(r, "casting_in_weight", None) or 0.0)
        casting_in = round(casting_in, 3) if casting_in else None


        casting_out = float(r.casting_out_weight) if r.casting_out_weight is not None else None
        if casting_out is not None:
            casting_out = round(casting_out, 3)

        out.append({
            "id": r.id,
            "date": r.date.isoformat() if r.date else None,
            "flask_no": r.flask_no,
            "tree_no": r.tree_no,
            "metal_name": r.metal_name,

            # what Cutting UI needs
            "casting_in_weight": casting_in,
            "casting_out_weight": casting_out,

            # keep backward compatibility with existing Cutting UI table column
            # (your Cutting UI currently uses field 'metal_weight' for the displayed weight column)
            "metal_weight": casting_out if casting_out is not None else casting_in,

            # optional: keep required metal too
            "required_metal_weight": float(r.required_metal_weight or 0.0),
        })

    return out


# @router.get("/job_bag_supply")
# def job_bag_supply_queue(
#     db: Session = Depends(get_db),
#     date_from: date | None = None,
#     date_to: date | None = None,
#     metal: str | None = None,
#     q: str | None = Query(None, description="search by flask_no OR tree_no OR bag"),
# ):
#     f = models.Flask
#     m = models.Metal
#     t = models.Tree

#     stmt = (
#         select(
#             f.id.label("flask_id"),
#             f.date,
#             f.flask_no,
#             t.tree_no.label("tree_no"),
#             m.name.label("metal_name"),
#         )
#         .join(m, m.id == f.metal_id)
#         .outerjoin(t, t.id == f.tree_id)
#         .where(f.status == models.Stage.job_bag_supply)
#         .order_by(f.date.desc(), m.name.asc(), f.flask_no.asc())
#     )

#     if date_from:
#         stmt = stmt.where(f.date >= date_from)
#     if date_to:
#         stmt = stmt.where(f.date <= date_to)
#     if metal:
#         stmt = stmt.where(m.name == metal)

#     rows = db.execute(stmt).all()
#     flask_ids = [r.flask_id for r in rows]

#     # ---- bag numbers (like flask_search) ----
#     bag_map = {fid: set() for fid in flask_ids}


#     if flask_ids:
#         # Flask-level bags
#         fb = models.FlaskBag
#         bag = models.Bag
#         for fid, bag_no in db.execute(
#             select(fb.flask_id, bag.bag_no)
#             .join(bag, bag.id == fb.bag_id)
#             .where(fb.flask_id.in_(flask_ids))
#         ).all():
#             if bag_no:
#                 bag_map[fid].add(str(bag_no))

#         # Tree-level bags (optional: include if flask has tree_id)
#         tb = models.TreeBag
#         # build tree_id mapping from rows
#         flask_tree = {r.flask_id: getattr(r, "tree_id", None) for r in rows}  # may not exist; safe fallback
#         # If your select doesn't include tree_id, do a tiny lookup:
#         flask_to_tree_id = dict(
#             db.execute(select(f.id, f.tree_id).where(f.id.in_(flask_ids))).all()
#         )
#         tree_ids = [tid for tid in flask_to_tree_id.values() if tid]

#         if tree_ids:
#             tree_to_flasks: dict[int, list[int]] = {}
#             for fid, tid in flask_to_tree_id.items():
#                 if tid:
#                     tree_to_flasks.setdefault(tid, []).append(fid)

#             for tid, bag_no in db.execute(
#                 select(tb.tree_id, bag.bag_no)
#                 .join(bag, bag.id == tb.bag_id)
#                 .where(tb.tree_id.in_(tree_ids))
#             ).all():
#                 if bag_no:
#                     for fid in tree_to_flasks.get(tid, []):
#                         bag_map[fid].add(str(bag_no))

#     # optional q filter includes bag no
#     if q:
#         like = q.strip().lower()
#         filtered = []
#         for r in rows:
#             bags_text = ", ".join(sorted(bag_map.get(r.flask_id, set())))
#             if (
#                 (r.flask_no and like in r.flask_no.lower())
#                 or (r.tree_no and like in r.tree_no.lower())
#                 or (bags_text and like in bags_text.lower())
#             ):
#                 filtered.append((r, bags_text))
#         rows_with_bags = filtered
#     else:
#         rows_with_bags = [(r, ", ".join(sorted(bag_map.get(r.flask_id, set())))) for r in rows]

#     out = []
#     for r, bags_text in rows_with_bags:
#         out.append(
#             {
#                 "flask_id": r.flask_id,
#                 "date": r.date.isoformat() if r.date else None,
#                 "flask_no": r.flask_no,
#                 "tree_no": r.tree_no,
#                 "metal_name": r.metal_name,
#                 "bag_nos_text": bags_text,  # NEW column
#             }
#         )

#     return out

@router.get("/job_bag_supply")
def job_bag_supply_queue(
    db: Session = Depends(get_db),
    date_from: date | None = None,
    date_to: date | None = None,
    metal: str | None = None,
    q: str | None = Query(None, description="search by flask_no OR tree_no OR bag"),
):
    from typing import Dict, Set, List

    f = models.Flask
    m = models.Metal
    t = models.Tree

    stmt = (
        select(
            f.id.label("flask_id"),
            f.date,
            f.flask_no,
            t.tree_no.label("tree_no"),
            m.name.label("metal_name"),
        )
        .join(m, m.id == f.metal_id)
        .outerjoin(t, t.id == f.tree_id)
        .where(f.status == models.Stage.job_bag_supply)
        .order_by(f.date.desc(), m.name.asc(), f.flask_no.asc())
    )

    if date_from:
        stmt = stmt.where(f.date >= date_from)
    if date_to:
        stmt = stmt.where(f.date <= date_to)
    if metal:
        stmt = stmt.where(m.name == metal)

    rows = db.execute(stmt).all()
    flask_ids = [int(r.flask_id) for r in rows]

    # ---- bag numbers (like flask_search), but using association TABLES ----
    bag_map: Dict[int, Set[str]] = {fid: set() for fid in flask_ids}

    if flask_ids:
        bag_tbl = models.Bag.__table__
        flask_bags_tbl = models.flask_bags
        tree_bags_tbl = models.tree_bags

        # Flask-level bags: flask_bags(flask_id, bag_id) -> bags(id, bag_no)
        for fid, bag_no in db.execute(
            select(flask_bags_tbl.c.flask_id, bag_tbl.c.bag_no)
            .select_from(flask_bags_tbl.join(bag_tbl, bag_tbl.c.id == flask_bags_tbl.c.bag_id))
            .where(flask_bags_tbl.c.flask_id.in_(flask_ids))
        ).all():
            if bag_no:
                bag_map[int(fid)].add(str(bag_no))

        # Tree-level bags: tree_bags(tree_id, bag_id) -> bags(id, bag_no)
        flask_to_tree_id = dict(
            db.execute(select(f.id, f.tree_id).where(f.id.in_(flask_ids))).all()
        )
        tree_ids = [int(tid) for tid in flask_to_tree_id.values() if tid is not None]

        if tree_ids:
            tree_to_flasks: Dict[int, List[int]] = {}
            for fid, tid in flask_to_tree_id.items():
                if tid is not None:
                    tree_to_flasks.setdefault(int(tid), []).append(int(fid))

            for tid, bag_no in db.execute(
                select(tree_bags_tbl.c.tree_id, bag_tbl.c.bag_no)
                .select_from(tree_bags_tbl.join(bag_tbl, bag_tbl.c.id == tree_bags_tbl.c.bag_id))
                .where(tree_bags_tbl.c.tree_id.in_(tree_ids))
            ).all():
                if bag_no:
                    for fid in tree_to_flasks.get(int(tid), []):
                        bag_map[fid].add(str(bag_no))

    # optional q filter includes bag no (same pattern you used)
    if q:
        like = q.strip().lower()
        filtered = []
        for r in rows:
            bags_text = ", ".join(sorted(bag_map.get(int(r.flask_id), set())))
            if (
                (r.flask_no and like in r.flask_no.lower())
                or (r.tree_no and like in r.tree_no.lower())
                or (bags_text and like in bags_text.lower())
            ):
                filtered.append((r, bags_text))
        rows_with_bags = filtered
    else:
        rows_with_bags = [(r, ", ".join(sorted(bag_map.get(int(r.flask_id), set())))) for r in rows]

    out = []
    for r, bags_text in rows_with_bags:
        out.append(
            {
                "flask_id": r.flask_id,
                "date": r.date.isoformat() if r.date else None,
                "flask_no": r.flask_no,
                "tree_no": r.tree_no,
                "metal_name": r.metal_name,
                "bag_nos_text": bags_text,
            }
        )

    return out



@router.get("/{stage}", name="List By Stage")
def list_by_stage(
    stage: models.Stage,
    flask_no: str | None = Query(None),
    db: Session = Depends(get_db),
):
    """List flasks by pipeline stage (waxing/casting metal in/casting/quenching/cutting/done)."""
    f = models.Flask
    m = models.Metal

    stmt = (
        select(f)
        .join(m)
        .where(f.status == stage)
        .order_by(
            f.date.desc(),
            m.name.asc(),
            f.flask_no.asc(),
        )
    )

    if flask_no:
        stmt = stmt.where(f.flask_no.ilike(f"%{flask_no}%"))

    flasks = db.execute(stmt.order_by(f.date.desc())).scalars().all()

    result: list[dict] = []
    for fl in flasks:
        item = {
            "id": fl.id,
            "date": fl.date.isoformat(),
            "flask_no": fl.flask_no,
            "metal_id": fl.metal_id,
            "metal_name": fl.metal.name if getattr(fl, "metal", None) else None,
            "status": fl.status.value,
        }

        supply_row = db.execute(
            select(models.Supply).where(models.Supply.flask_id == fl.id)
        ).scalar_one_or_none()

        # add Tree No for display / search
        tno = db.execute(
            select(models.Tree.tree_no).where(models.Tree.id == fl.tree_id)
        ).scalar_one_or_none()
        item["tree_no"] = tno


        if stage in (
            models.Stage.casting,
            models.Stage.quenching,
            models.Stage.casting_metal_out,
            models.Stage.cutting,
            models.Stage.done,
        ) and supply_row:
            
            # total_supplied = (
            #     float(supply_row.scrap_supplied or 0)
            #     + float(getattr(supply_row, "fine_24k_supplied", 0) or 0)
            #     + float(getattr(supply_row, "alloy_supplied", 0) or 0)
            # )
            # NEW: Supply now stores totals directly
            # item["metal_weight"] = round(float(getattr(supply_row, "metal_supplied_weight", 0) or 0), 3)

            # # Optional: if you want to surface these too in queues
            # item["casting_in_weight"] = round(float(getattr(supply_row, "casting_in_weight", 0) or 0), 3)
            # item["transit_loss"] = round(float(getattr(supply_row, "transit_loss", 0) or 0), 3)

            # item["metal_weight"] = round(total_supplied, 3)

            metal_supplied = round(float(getattr(supply_row, "metal_supplied_weight", 0) or 0), 3)
            casting_in = round(float(getattr(supply_row, "casting_in_weight", 0) or 0), 3)

            item["metal_supplied_weight"] = metal_supplied      # optional, if you want it available to UI
            item["casting_in_weight"] = casting_in              # already used elsewhere
            item["transit_loss"] = round(float(getattr(supply_row, "transit_loss", 0) or 0), 3)

            # ✅ what the stage pages display in their "metal_weight" column:
            if stage in (models.Stage.casting, 
                         models.Stage.quenching,
                         models.Stage.casting_metal_out,
                         ):
                item["metal_weight"] = casting_in               # SHOW casting-in in Casting queue
            else:
                item["metal_weight"] = metal_supplied           # keep other stages as supplied (or adjust as you like)


        else:
            waxing_row = db.execute(
                select(models.WaxingEntry).where(models.WaxingEntry.flask_id == fl.id)
            ).scalar_one_or_none()
            if waxing_row:
                item["metal_weight"] = float(waxing_row.metal_weight)

        if stage == models.Stage.quenching:
            try:
                qrec = db.execute(
                    select(models.Quenching).where(models.Quenching.flask_id == fl.id)
                ).scalar_one_or_none()
                if qrec:
                    item["quenching_time_min"] = qrec.quenching_time_min
                    item["ready_at"] = qrec.ready_at.isoformat()
                    from datetime import timezone as _tz, datetime as _dt
                    now = _dt.now(_tz.utc)
                    ready = qrec.ready_at
                    if ready.tzinfo is None:
                        ready = ready.replace(tzinfo=_tz.utc)
                    mins_left = int(max(0, (ready - now).total_seconds() // 60))
                    item["minutes_left"] = mins_left
            except Exception:
                pass

        result.append(item)

    return result

