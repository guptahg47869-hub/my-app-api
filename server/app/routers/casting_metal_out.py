from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session
from sqlalchemy import select
from datetime import datetime
from decimal import Decimal

from ..db import get_db
from .. import models, schemas
from ..websockets import manager

router = APIRouter(prefix="/casting_metal_out", tags=["casting_metal_out"])


def _total_supplied_from_supply(sup: models.Supply) -> Decimal:
    # Keep consistent with existing “total supplied” logic in queue.py :contentReference[oaicite:4]{index=4}
    return (
        Decimal(str(getattr(sup, "scrap_supplied", 0) or 0))
        + Decimal(str(getattr(sup, "fine_24k_supplied", 0) or 0))
        + Decimal(str(getattr(sup, "alloy_supplied", 0) or 0))
    )


@router.post("")
async def post_casting_metal_out(payload: schemas.CastingMetalOutCreate, db: Session = Depends(get_db)):
    if payload.flask_id is None:
        raise HTTPException(422, "flask_id required")

    flask = db.get(models.Flask, payload.flask_id)
    if not flask or flask.status != models.Stage.casting_metal_out:
        raise HTTPException(400, "Flask not in casting_metal_out stage")

    sup = db.execute(
        select(models.Supply).where(models.Supply.flask_id == flask.id)
    ).scalar_one_or_none()
    if not sup:
        raise HTTPException(400, "No Supply record found for this flask")

    casting_in = _total_supplied_from_supply(sup)

    try:
        casting_out = Decimal(str(payload.casting_out_weight or 0))
    except Exception:
        raise HTTPException(400, "Invalid casting_out_weight")

    if casting_out < 0:
        raise HTTPException(400, "casting_out_weight must be >= 0")

    scrap_loss = casting_in - casting_out
    now = datetime.utcnow()

    try:
        row = db.execute(
            select(models.CastingMetalOut).where(models.CastingMetalOut.flask_id == flask.id)
        ).scalar_one_or_none()

        if row:
            row.casting_in_weight = float(casting_in)
            row.casting_out_weight = float(casting_out)
            row.scrap_loss = float(scrap_loss)
            row.posted_at = now
            row.posted_by = payload.posted_by
        else:
            db.add(models.CastingMetalOut(
                flask_id=flask.id,
                casting_in_weight=float(casting_in),
                casting_out_weight=float(casting_out),
                scrap_loss=float(scrap_loss),
                posted_by=payload.posted_by,
            ))

        flask.status = models.Stage.cutting
        flask.updated_at = now

        db.commit()
    except Exception:
        db.rollback()
        raise

    await manager.broadcast({"event": "casting_metal_out_posted", "flask_id": flask.id})
    return {
        "flask_id": flask.id,
        "moved_to": "cutting",
        "casting_in_weight": float(casting_in),
        "casting_out_weight": float(casting_out),
        "scrap_loss": float(scrap_loss),
    }
