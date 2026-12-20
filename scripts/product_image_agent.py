#!/usr/bin/env python3
"""Conservative product-photo finder: official manufacturer first, retailer fallback second."""
import argparse, io, json, re, sys, time
from pathlib import Path
from urllib.parse import urlparse, urljoin

import requests
from bs4 import BeautifulSoup
from ddgs import DDGS
from PIL import Image
from unidecode import unidecode

ROOT=Path(__file__).resolve().parents[1]
PRODUCTS=ROOT/"products.js"
DOMAINS=ROOT/"official_domains.json"
REVIEW=ROOT/"image-review.json"
IMGDIR=ROOT/"assets"/"products"
UA="PRA-S3-ProductImageBot/1.0 (+https://github.com/3VoiD21/PRA-S3)"
STOP={"тм","тов","пп","фоп","шт","кг","г","мл","л","уп","упак","для","та","і","the","and","with","kg","ml"}

def load_products():
    text=PRODUCTS.read_text(encoding="utf-8")
    m=re.search(r"window\.PRODUCTS\s*=\s*(\[.*\])\s*;?\s*$",text,re.S)
    if not m: raise RuntimeError("Не удалось разобрать window.PRODUCTS в products.js")
    return json.loads(m.group(1))

def save_products(items):
    PRODUCTS.write_text("/* Каталог товаров. imageSource* — происхождение фотографии. */\nwindow.PRODUCTS = "+json.dumps(items,ensure_ascii=False,indent=2)+";\n",encoding="utf-8")

def words(s):
    return {x for x in re.findall(r"[a-z0-9]{2,}",unidecode(str(s or "")).lower()) if x not in STOP}

def slug(s): return re.sub(r"[^a-z0-9]","",unidecode(str(s or "")).lower())

def official(host,brand,domains):
    host=(host or "").lower().removeprefix("www.")
    listed=[str(x).lower().removeprefix("www.") for x in domains.get(brand,[])]
    if any(host==d or host.endswith("."+d) for d in listed): return True
    b=slug(brand)
    return len(b)>=4 and bool(re.search(r"(?:^|[.-])"+re.escape(b)+r"(?:[.-]|$)",host))

def discover_pages(p,domains):
    brand=str(p.get("manufacturer") or "").strip()
    if not brand: return []
    q=f'{brand} {p.get("name","")} {p.get("type","")} product'
    results=[]
    for attempt in (1,2):
        try: results=list(DDGS().text(q,max_results=10,safesearch="moderate")); break
        except Exception as e:
            msg=str(e)
            if attempt==1 and ("limit" in msg.lower() or "202" in msg or "429" in msg):
                print(f"Search limit for {p.get('id')}, pause 30s",file=sys.stderr); time.sleep(30); continue
            print(f"Search error for {p.get('id')}: {e}",file=sys.stderr); return []
    official_pages=[]; shops=[]
    wanted=words(p.get("name",""))|words(p.get("type",""))
    for r in results:
        url=r.get("href") or r.get("url")
        if not url: continue
        host=urlparse(url).hostname or ""
        found=words(str(r.get("title",""))+" "+str(r.get("body","")))
        score=len(wanted & found)+2*bool(words(brand)&found)
        if score<2: continue
        item=(score,url,host)
        (official_pages if official(host,brand,domains) else shops).append(item)
    return sorted(official_pages,reverse=True)+sorted(shops,reverse=True)

def image_urls(page):
    try:
        r=requests.get(page,headers={"User-Agent":UA},timeout=18)
        if r.status_code!=200 or "text/html" not in r.headers.get("content-type",""): return []
        soup=BeautifulSoup(r.text[:2000000],"html.parser"); found=[]
        for sel,attr in [('meta[property="og:image"]',"content"),('meta[name="twitter:image"]',"content"),('meta[property="og:image:secure_url"]',"content")]:
            for t in soup.select(sel):
                if t.get(attr): found.append(urljoin(page,t[attr]))
        for t in soup.find_all("script",type="application/ld+json"):
            try: data=json.loads(t.string or t.get_text())
            except Exception: continue
            stack=data if isinstance(data,list) else [data]
            while stack:
                x=stack.pop()
                if isinstance(x,dict):
                    if isinstance(x.get("@graph"),list): stack.extend(x["@graph"])
                    if str(x.get("@type","")).lower() in ("product","individualproduct"):
                        im=x.get("image")
                        if isinstance(im,str): found.append(urljoin(page,im))
                        elif isinstance(im,list): found.extend(urljoin(page,z) for z in im if isinstance(z,str))
                        elif isinstance(im,dict) and im.get("url"): found.append(urljoin(page,im["url"]))
        return list(dict.fromkeys(x for x in found if x.startswith("http")))
    except requests.RequestException: return []

def get_image(url):
    try:
        r=requests.get(url,headers={"User-Agent":UA},timeout=20,stream=True)
        if r.status_code!=200 or not r.headers.get("content-type","").lower().startswith("image/"): return None
        chunks=[]; size=0
        for c in r.iter_content(65536):
            size+=len(c)
            if size>8*1024*1024: return None
            chunks.append(c)
        data=b"".join(chunks); im=Image.open(io.BytesIO(data)); im.verify()
        im=Image.open(io.BytesIO(data)).convert("RGB")
        if im.width<220 or im.height<220: return None
        im.thumbnail((900,900))
        return im
    except Exception: return None

def process(p,domains):
    if p.get("image"): return "already_has_image"
    brand=str(p.get("manufacturer") or "").strip()
    if not brand:
        p["imageStatus"]="needs_manual_review"; p["imageReviewReason"]="missing_manufacturer"
        return "needs_manual_review"
    for score,page,host in discover_pages(p,domains):
        for src in image_urls(page):
            im=get_image(src)
            if im is None: continue
            name=re.sub(r"[^a-z0-9]+","-",unidecode(p.get("name","")).lower()).strip("-")[:48]
            filename=f'{p.get("id")}-{name or "product"}.webp'
            IMGDIR.mkdir(parents=True,exist_ok=True); im.save(IMGDIR/filename,"WEBP",quality=88,method=6)
            kind="official" if official(host,brand,domains) else "unofficial"
            p.update({"image":"assets/products/"+filename,"imageSourceType":kind,"imageSourceUrl":page,"imageSourceImageUrl":src,"imageSourceDomain":host,"imageStatus":"found"})
            p.pop("imageReviewReason",None)
            print(f'{p.get("id")}: {kind} photo from {host}')
            return kind
        time.sleep(.5)
    p["imageStatus"]="needs_manual_review"; p["imageReviewReason"]="no_verified_product_image_found"
    return "needs_manual_review"

def write_review(items):
    queue=[{"id":p.get("id"),"name":p.get("name"),"manufacturer":p.get("manufacturer",""),"category":p.get("category"),"type":p.get("type"),"reason":p.get("imageReviewReason","missing_manufacturer"),"status":"needs_manual_review"} for p in items if p.get("imageStatus")=="needs_manual_review" or (not p.get("manufacturer") and not p.get("image"))]
    data={"generatedAt":time.strftime("%Y-%m-%dT%H:%M:%SZ",time.gmtime()),"summary":{"totalProducts":len(items),"reviewCount":len(queue),"withImages":sum(bool(p.get("image")) for p in items),"officialImages":sum(p.get("imageSourceType")=="official" for p in items),"unofficialImages":sum(p.get("imageSourceType")=="unofficial" for p in items)},"items":queue}
    REVIEW.write_text(json.dumps(data,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
def main():
    ap=argparse.ArgumentParser(); ap.add_argument("--limit",type=int,default=0,help="0 = все товары"); ap.add_argument("--retry",action="store_true",help="повторить товары, где фото уже не нашлось"); args=ap.parse_args()
    items=load_products(); domains=json.loads(DOMAINS.read_text(encoding="utf-8")) if DOMAINS.exists() else {}
    todo=[p for p in items if not p.get("image") and p.get("manufacturer") and (args.retry or p.get("imageStatus")!="needs_manual_review")]
    if args.limit>0: todo=todo[:args.limit]
    counts={}
    for n,p in enumerate(todo,1):
        print(f'[{n}/{len(todo)}] {p.get("id")}: {p.get("name")}',flush=True)
        result=process(p,domains); counts[result]=counts.get(result,0)+1; time.sleep(1)
        if n%25==0:
            save_products(items); write_review(items); print("checkpoint saved:",json.dumps(counts,ensure_ascii=False),flush=True)
    for p in items:
        if not p.get("manufacturer") and not p.get("image"):
            p["imageStatus"]="needs_manual_review"; p["imageReviewReason"]="missing_manufacturer"
    save_products(items); write_review(items)
    print("Summary:",json.dumps(counts,ensure_ascii=False))

if __name__=="__main__": main()
