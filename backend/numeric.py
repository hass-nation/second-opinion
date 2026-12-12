"""Conservative deterministic checks for explicitly labelled monetary amounts."""
import re
from decimal import Decimal

PATTERN = re.compile(r"\b(?P<metric>revenue|profit|valuation|debt|cost)\s*(?:was|is|of|:|=)?\s*(?P<currency>£|\$|€|GBP\s*|USD\s*|EUR\s*)(?P<number>\d[\d,]*(?:\.\d+)?)\s*(?P<scale>billion|million|thousand|bn|m|k)?\b", re.I)
SCALES = {"billion":10**9,"bn":10**9,"million":10**6,"m":10**6,"thousand":1000,"k":1000,"":1}
CURRENCIES = {"£":"GBP","$":"USD","€":"EUR"}

def numeric_checks(documents):
    groups={}
    for doc in documents:
        for m in PATTERN.finditer(doc["text"]):
            currency=m["currency"].strip().upper()
            currency=CURRENCIES.get(currency,currency)
            value=Decimal(m["number"].replace(",",""))*SCALES[(m["scale"] or "").lower()]
            key=(m["metric"].lower(),currency)
            groups.setdefault(key,[]).append({"document_id":doc["id"],"quote":m.group(0),"amount":str(value.normalize())})
    findings=[]
    for (metric,currency),items in groups.items():
        if len({Decimal(i["amount"]) for i in items})>1 and len({i["document_id"] for i in items})>1:
            findings.append({"id":"N"+str(len(findings)+1),"metric":metric,"currency":currency,"status":"potential_discrepancy","observations":items,"note":"Check reporting periods, entities and accounting definitions before concluding contradiction."})
    return findings
