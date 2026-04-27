from datetime import datetime
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..db import get_db
from .. import models, schemas
from ..websockets import manager

router = APIRouter(prefix="/job_bag_supply", tags=["job_bag_supply"])


@router.post("")
async def post_job_bag_supply(payload: schemas.JobBagSupplyCreate, db: Session = Depends(get_db)):
    flask = db.get(models.Flask, payload.flask_id)
    if not flask:
        raise HTTPException(status_code=404, detail="Flask not found")

    if flask.status != models.Stage.job_bag_supply:
        raise HTTPException(status_code=400, detail="Flask not in job_bag_supply stage")

    now = datetime.utcnow()

    try:
        row = db.execute(
            select(models.JobBagSupply).where(models.JobBagSupply.flask_id == flask.id)
        ).scalar_one_or_none()

        if row:
            row.posted_by = payload.posted_by
            row.posted_at = now
        else:
            db.add(
                models.JobBagSupply(
                    flask_id=flask.id,
                    posted_by=payload.posted_by,
                    posted_at=now,
                )
            )

        # Move to Done
        flask.status = models.Stage.done
        flask.updated_at = now

        db.commit()
    except Exception:
        db.rollback()
        raise

    await manager.broadcast({"event": "job_bag_supply_posted", "flask_id": flask.id})
    return {"flask_id": flask.id, "moved_to": "done"}
