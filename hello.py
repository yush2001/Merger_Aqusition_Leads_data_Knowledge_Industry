import requests
r = requests.get(
    "https://search.sunbiz.org/Inquiry/CorporationSearch/ByName",
    params={"SearchTerm": "Training", "ListNameOrder": ""},
    headers={"User-Agent": "Mozilla/5.0"}
)
print(r.text[:3000])