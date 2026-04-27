# trees.py — FULL FILE with DEBUG prints (behavior unchanged)

from fastapi import APIRouter, Depends, HTTPException
from fastapi import UploadFile, File
import os
from pathlib import Path

from sqlalchemy.orm import Session
from sqlalchemy import select, and_
from datetime import date as dtdate
import re

from ..db import get_db
from .. import models, schemas
from ..formulas import est_metal_weight  # your existing helper

import os, mimetypes, boto3

# ======== IMPORT-TIME DEBUG SNAPSHOT ========
print("DEBUG: import S3 env -> S3_BUCKET=", os.environ.get('S3_BUCKET'),
      " S3_REGION=", os.environ.get('S3_REGION'), flush=True)

b = os.environ['S3_BUCKET']
r = os.environ['S3_REGION']
print("DEBUG: using bucket=", b, " region=", r, flush=True)

s3 = boto3.client('s3', region_name=r)
print("DEBUG: boto3 client created with region_name=", r, flush=True)

def fix(key):
    ctype = mimetypes.guess_type(key)[0] or 'image/jpeg'
    print(f"DEBUG: fix() running for key={key} ctype={ctype}", flush=True)
    s3.copy_object(
        Bucket=b, CopySource={'Bucket': b, 'Key': key}, Key=key,
        MetadataDirective='REPLACE',
        ContentType=ctype,
        ContentDisposition='inline',
    )
    print('fixed', key, ctype, flush=True)

# WARNING: this loop runs at import-time (as in your original code)
for obj in boto3.resource('s3').Bucket(b).objects.filter(Prefix='trees/'):
    print("DEBUG: import-time loop fix() on", obj.key, flush=True)
    fix(obj.key)

router = APIRouter(prefix="/trees", tags=["trees"])

@router.get('/next_number')
def get_next_tree_number(db: Session = Depends(get_db)):
    """Return the next global tree number like TREE-000001 (no daily reset)."""
    rows = db.query(models.Tree.tree_no).all()
    max_seq = 0
    for (s,) in rows:
        if not s:
            continue
        m = re.search(r'(\d+)$', s.strip())
        if m:
            n = int(m.group(1))
            if n > max_seq:
                max_seq = n
    next_seq = max_seq + 1
    return {'tree_no': f'TREE-{next_seq:06d}'}

@router.post("", response_model=schemas.TreeOut)
def create_tree(payload: schemas.TreeCreate, db: Session = Depends(get_db)):
    print("DEBUG: create_tree called with payload.tree_no=", payload.tree_no,
          " metal_id=", payload.metal_id, flush=True)

    # Validate metal
    metal = db.get(models.Metal, payload.metal_id)
    if not metal:
        print("DEBUG: invalid metal_id ->", payload.metal_id, flush=True)
        raise HTTPException(status_code=400, detail="invalid metal_id")

    exists = db.execute(
        select(models.Tree).where(models.Tree.tree_no == payload.tree_no)
    ).scalar_one_or_none()
    if exists:
        print("DEBUG: duplicate tree_no ->", payload.tree_no, flush=True)
        raise HTTPException(status_code=409, detail="A tree with this Tree No already exists")

    tree_wt = float(payload.tree_weight)
    est = est_metal_weight(tree_wt, metal.name)

    tree = models.Tree(
        date=payload.date,
        tree_no=payload.tree_no.strip(),
        metal_id=payload.metal_id,
        gasket_weight=payload.gasket_weight,   # may be None (legacy)
        total_weight=payload.total_weight,     # may be None (legacy)
        tree_weight=tree_wt,
        est_metal_weight=est,
        status=models.TreeStatus.transit,
        posted_by=payload.posted_by,
    )

    db.add(tree)
    db.flush()  # get tree.id
    print("DEBUG: created tree id=", tree.id, flush=True)

    # --- upsert/attach bags ---
    bag_nos = [b.strip().upper() for b in (payload.bag_nos or []) if b and b.strip()]
    print("DEBUG: bag_nos parsed ->", bag_nos, flush=True)
    if bag_nos:
        existing = db.query(models.Bag).filter(models.Bag.bag_no.in_(bag_nos)).all()
        existing_by_no = {b.bag_no: b for b in existing}
        to_attach = []
        for bno in bag_nos:
            bag = existing_by_no.get(bno)
            if not bag:
                bag = models.Bag(bag_no=bno)
                db.add(bag)
                db.flush()  # get bag.id
                print("DEBUG: created new bag ->", bno, " id=", bag.id, flush=True)
            to_attach.append(bag)
        tree.bags = list({*tree.bags, *to_attach})
        print("DEBUG: attached bags ->", [b.bag_no for b in tree.bags], flush=True)

    db.commit()
    db.refresh(tree)
    print("DEBUG: tree committed id=", tree.id, flush=True)

    return schemas.TreeOut(
        id=tree.id,
        date=tree.date,
        tree_no=tree.tree_no,
        metal_id=tree.metal_id,
        metal_name=metal.name,
        gasket_weight=tree.gasket_weight,
        total_weight=tree.total_weight,
        tree_weight=tree.tree_weight,
        est_metal_weight=tree.est_metal_weight,
        status=models.TreeStatus.transit.value if hasattr(models.TreeStatus.transit, "value") else models.TreeStatus.transit,
        bag_nos=[b.bag_no for b in tree.bags],
    )

# put this near the top, same UPLOAD_ROOT default as main.py
UPLOAD_ROOT = os.path.abspath(os.getenv("UPLOAD_ROOT", "uploads"))
print("DEBUG: UPLOAD_ROOT =", UPLOAD_ROOT, flush=True)

@router.post("/{tree_id}/photo")
def upload_tree_photo(tree_id: int, file: UploadFile = File(...), db: Session = Depends(get_db)):
    print("DEBUG[photo]: called tree_id=", tree_id, " filename=", file.filename, flush=True)

    # Validate tree
    tree = db.get(models.Tree, tree_id)
    if not tree:
        print("DEBUG[photo]: 404 Tree not found", flush=True)
        raise HTTPException(status_code=404, detail="Tree not found")

    # Validate S3 configuration (hard fail if missing)  (UNCHANGED)
    import os, mimetypes, logging, traceback
    S3_BUCKET = os.getenv("S3_BUCKET")
    S3_REGION = os.getenv("S3_REGION")
    S3_PUBLIC = (os.getenv("S3_PUBLIC", "false").lower() == "true")
    S3_PRESIGN_EXPIRE = int(os.getenv("S3_PRESIGN_EXPIRE", "3600") or 3600)

    print("DEBUG[photo]: ENV S3_BUCKET=", S3_BUCKET, " S3_REGION=", S3_REGION,
          " S3_PUBLIC=", S3_PUBLIC, " S3_PRESIGN_EXPIRE=", S3_PRESIGN_EXPIRE, flush=True)

    if not (S3_BUCKET and S3_REGION and os.getenv("AWS_ACCESS_KEY_ID") and os.getenv("AWS_SECRET_ACCESS_KEY")):
        print("DEBUG[photo]: S3 config missing or no static keys present", flush=True)
        raise HTTPException(
            status_code=500,
            detail="S3 not configured: set S3_BUCKET, S3_REGION, AWS_ACCESS_KEY_ID, AWS_SECRET_ACCESS_KEY"
        )

    # Read file bytes
    try:
        file.file.seek(0)
        raw = file.file.read()
        data = raw or b""
        print("DEBUG[photo]: read bytes =", (0 if raw is None else len(raw)), flush=True)
    except Exception as e:
        print("DEBUG[photo]: READ FAILED:", type(e).__name__, str(e), flush=True)
        raise

    if not data:
        print("DEBUG[photo]: EMPTY UPLOAD; check form field name 'file' and client", flush=True)
        raise HTTPException(status_code=400, detail="Empty upload")

    # Build object key and content-type
    from pathlib import Path as _P
    safe_name = _P(file.filename or "upload.jpg").name
    key = f"trees/{tree_id}/{safe_name}"
    content_type = file.content_type or mimetypes.guess_type(safe_name)[0] or "image/jpeg"
    print("DEBUG[photo]: key=", key, " content_type=", content_type, flush=True)

    # Upload to S3 (no fallback)
    try:
        import boto3
        s3 = boto3.client("s3", region_name=S3_REGION)
        print(f"DEBUG[photo]: calling s3.put_object bucket={S3_BUCKET} key={key} bytes={len(data)}", flush=True)
        resp = s3.put_object(
            Bucket=S3_BUCKET,
            Key=key,
            Body=data,
            ContentType=content_type,
            ContentDisposition="inline",   # make browsers open, not download
        )
        print("DEBUG[photo]: put_object OK, ETag=", resp.get("ETag"), " VersionId=", resp.get("VersionId"), flush=True)
    except Exception as ex:
        print("DEBUG[photo]: [S3] put_object failed:", type(ex).__name__, str(ex), flush=True)
        import traceback as _tb
        _tb.print_exc()
        raise HTTPException(status_code=502, detail=f"S3 upload failed: {type(ex).__name__}: {ex}")

    # Hard verify: HEAD + LIST (readability)
    try:
        head = s3.head_object(Bucket=S3_BUCKET, Key=key)
        print("DEBUG[photo]: head_object ContentLength=", head.get("ContentLength"),
              " ContentType=", head.get("ContentType"), flush=True)
    except Exception as ex:
        print("DEBUG[photo]: head_object FAILED:", type(ex).__name__, str(ex), flush=True)

    try:
        li = s3.list_objects_v2(Bucket=S3_BUCKET, Prefix=key, MaxKeys=1)
        found = (li.get("KeyCount") or 0) > 0
        print("DEBUG[photo]: list_objects found=", found, " contents=",
              [o.get("Key") for o in (li.get("Contents") or [])], flush=True)
    except Exception as ex:
        print("DEBUG[photo]: list_objects FAILED:", type(ex).__name__, str(ex), flush=True)

    # Persist the S3 key (not the URL) and return URL (public or presigned)
    tree.photo_path = key
    db.commit()
    print("DEBUG[photo]: DB commit done; photo_path=", key, flush=True)

    if S3_PUBLIC:
        url = f"https://{S3_BUCKET}.s3.{S3_REGION}.amazonaws.com/{key}"
        print("DEBUG[photo]: public URL =", url, flush=True)
    else:
        url = s3.generate_presigned_url(
            "get_object",
            Params={
                "Bucket": S3_BUCKET,
                "Key": key,
                "ResponseContentDisposition": "inline",
                "ResponseContentType": content_type,
            },
            ExpiresIn=S3_PRESIGN_EXPIRE,
        )
        print("DEBUG[photo]: presigned URL len =", len(url), flush=True)

    print("DEBUG[photo]: DONE", flush=True)
    return {"photo_url": url}
