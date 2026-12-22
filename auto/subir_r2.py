"""
Sube docs/data/ al bucket de R2 (nba/data/...), de donde lo lee la web sin gastar builds de Cloudflare Pages
(functions/nba/data/[[path]].js de serieA-predictor). Solo sube lo que cambió (compara el MD5 con el ETag de R2) y
borra lo que ya no existe. index.json va de último: cuando la portada cambia, los partidos que enlaza ya están.
Las simulaciones (sims/<id>.bin) no están en git: se suben las que haya en el disco y solo se borran de R2 las de
partidos que ya tienen resultado (o que ya no están publicados).

    python auto/subir_r2.py [--ensayo]     # --ensayo: dice qué haría, sin tocar nada

Variables: R2_ACCOUNT_ID, R2_ACCESS_KEY_ID, R2_SECRET_ACCESS_KEY, R2_BUCKET.
"""
import hashlib, json, os, sys
from concurrent.futures import ThreadPoolExecutor

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.path.join(HERE, "docs", "data")
PREFIX = "nba/data/"
TIPOS = {".json": "application/json; charset=utf-8", ".bin": "application/octet-stream"}
MAX_BORRAR = 0.2  # si habría que borrar más de esta parte de lo que hay en R2, algo anda mal: no se borra


def locales():
    out = {}
    for d, _, fs in os.walk(DATA):
        for f in fs:
            p = os.path.join(d, f)
            with open(p, "rb") as fh:
                out[os.path.relpath(p, DATA).replace(os.sep, "/")] = (p, hashlib.md5(fh.read()).hexdigest())
    return out


def remotos(s3, bucket):
    out = {}
    for page in s3.get_paginator("list_objects_v2").paginate(Bucket=bucket, Prefix=PREFIX):
        for o in page.get("Contents", []):
            out[o["Key"][len(PREFIX):]] = o["ETag"].strip('"')
    return out


def sim_vigente(k):
    """¿k es la muestra de un partido publicado y sin jugar? Que falte en el disco no quiere decir que sobre."""
    p = os.path.join(DATA, os.path.basename(k)[:-4] + ".json")
    if not (k.startswith("sims/") and os.path.exists(p)):
        return False
    with open(p, encoding="utf-8") as f:
        return "result" not in json.load(f)


def sincronizar(s3, bucket, ensayo=False):
    loc, rem = locales(), remotos(s3, bucket)
    if "index.json" not in loc:
        raise SystemExit("No está docs/data/index.json: no se toca R2.")
    subir = sorted(k for k, (_, md5) in loc.items() if rem.get(k) != md5)
    sobra = sorted(k for k in set(rem) - set(loc) if not sim_vigente(k))
    print(f"{len(loc)} archivos, {len(rem)} en R2: {len(subir)} por subir, {len(sobra)} por borrar")
    if ensayo:
        return subir, sobra

    def put(k):
        p = loc[k][0]
        with open(p, "rb") as f:
            s3.put_object(Bucket=bucket, Key=PREFIX + k, Body=f.read(),
                          ContentType=TIPOS.get(os.path.splitext(k)[1], "application/octet-stream"))

    with ThreadPoolExecutor(16) as ex:
        list(ex.map(put, [k for k in subir if k != "index.json"]))
    if "index.json" in subir:
        put("index.json")
    if len(sobra) > max(20, MAX_BORRAR * len(rem)):
        print(f"::warning::{len(sobra)} archivos sobran en R2: son demasiados, no se borran.")
    else:
        for k in sobra:
            s3.delete_object(Bucket=bucket, Key=PREFIX + k)
    return subir, sobra


def main():
    faltan = [v for v in ("R2_ACCOUNT_ID", "R2_ACCESS_KEY_ID", "R2_SECRET_ACCESS_KEY", "R2_BUCKET") if not os.environ.get(v)]
    if faltan:
        print("::notice::R2 aún no está configurado (faltan " + ", ".join(faltan) + "): no se sube nada.")
        return
    import boto3
    s3 = boto3.client("s3", endpoint_url=f"https://{os.environ['R2_ACCOUNT_ID']}.r2.cloudflarestorage.com",
                      aws_access_key_id=os.environ["R2_ACCESS_KEY_ID"],
                      aws_secret_access_key=os.environ["R2_SECRET_ACCESS_KEY"], region_name="auto")
    sincronizar(s3, os.environ["R2_BUCKET"], "--ensayo" in sys.argv)


if __name__ == "__main__":
    main()
