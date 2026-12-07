"""M0-ENV-04 冒烟：pymilvus 建集合 → 插入 → 检索"""
from pymilvus import MilvusClient, DataType

c = MilvusClient(uri="http://192.168.27.129:19530")
name = "smoke_env04"
if c.has_collection(name):
    c.drop_collection(name)

schema = c.create_schema(auto_id=True)
schema.add_field("id", DataType.INT64, is_primary=True, auto_id=True)
schema.add_field("vec", DataType.FLOAT_VECTOR, dim=8)
schema.add_field("tag", DataType.VARCHAR, max_length=32)
index_params = c.prepare_index_params()
index_params.add_index("vec", index_type="AUTOINDEX", metric_type="COSINE")
c.create_collection(name, schema=schema, index_params=index_params)

rows = [{"vec": [0.1 * i] * 8, "tag": f"t{i}"} for i in range(1, 6)]
c.insert(name, rows)
c.flush(name)
res = c.search(name, data=[[0.1, 0.1, 0.1, 0.1, 0.1, 0.1, 0.1, 0.1]], limit=2,
               output_fields=["tag"])
print("search top:", [(h["entity"]["tag"], round(h["distance"], 3)) for h in res[0]])
print("count:", c.get_collection_stats(name)["row_count"])
c.drop_collection(name)
print("M0-ENV-04 SMOKE: PASS")
