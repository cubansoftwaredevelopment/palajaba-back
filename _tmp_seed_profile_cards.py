from copy import deepcopy
from datetime import UTC, datetime

import bcrypt
from bson import ObjectId
from pymongo import MongoClient

db = MongoClient("mongodb://localhost:27017")["ecommerce"]
src = db.registrations.find_one({"store_slug": "startup"})
assert src
db.registrations.delete_many({"store_slug": "tmp-profile-cards"})
doc = dict(src)
doc["_id"] = ObjectId()
doc["store_name"] = "tmp profile cards"
doc["store_slug"] = "tmp-profile-cards"
doc["phone"] = "59990015"
doc["email"] = "tmp.profile.cards@example.test"
doc["password_hash"] = bcrypt.hashpw(b"clave123", bcrypt.gensalt()).decode()
doc["transfer_id"] = "TMP-PROFILE-CARDS"
doc["profile_completed"] = True
doc["qvapay_username"] = "tmpcards"
doc["qvapay_verified_at"] = datetime.now(UTC)
doc["qvapay_prompt_dismissed"] = True
db.registrations.insert_one(doc)

src_id = str(src["_id"])
dst_id = str(doc["_id"])
db.catalog_products.delete_many({"seller_id": dst_id})
db.catalog_categories.delete_many({"seller_id": dst_id})
cat = db.catalog_categories.find_one({"seller_id": src_id})
new_cat_id = ObjectId()
if cat:
    cat = dict(cat)
    cat["_id"] = new_cat_id
    cat["seller_id"] = dst_id
    db.catalog_categories.insert_one(cat)
products = list(db.catalog_products.find({"seller_id": src_id}))
assert products
for i in range(5):
    product = deepcopy(products[i % len(products)])
    product["_id"] = ObjectId()
    product["seller_id"] = dst_id
    product["category_id"] = new_cat_id
    product["name"] = f"tmp producto {i + 1}"
    product["created_at"] = datetime.now(UTC)
    product["updated_at"] = datetime.now(UTC)
    db.catalog_products.insert_one(product)
print("created", dst_id)
