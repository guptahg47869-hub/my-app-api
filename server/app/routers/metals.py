from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session
from sqlalchemy import select
from ..db import get_db
from .. import models
from .. import schemas

router = APIRouter(prefix="/metals", tags=["metals"])


@router.get("")
def list_metals(db: Session = Depends(get_db)):
    rows = db.execute(select(models.Metal).order_by(models.Metal.name)).scalars().all()
    return [
        {
            "id": m.id,
            "name": m.name,
            "casting_temp_override": float(m.casting_temp_override) if m.casting_temp_override is not None else None,
            "oven_temp_override": float(m.oven_temp_override) if m.oven_temp_override is not None else None,
        }
        for m in rows
    ]


@router.patch("/{metal_id}/temps")
def update_metal_temps(metal_id: int, payload: schemas.MetalTempsUpdate, db: Session = Depends(get_db)):
    metal = db.get(models.Metal, metal_id)
    if not metal:
        raise HTTPException(status_code=404, detail="Metal not found")

    if payload.casting_temp is not None:
        metal.casting_temp_override = payload.casting_temp
    if payload.oven_temp is not None:
        metal.oven_temp_override = payload.oven_temp

    db.commit()
    return {"ok": True, "metal_id": metal_id}
