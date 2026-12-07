# 知识检索评测集（M2-E2E-02）

本目录存放检索评测的**格式样例**与说明。`retrieval_eval.sample.jsonl` 中的文档名与段序号是
占位示例，**不是真实评测集**；验收时必须替换为目标环境中的真实文档与人工标注。

## 1. 评测集格式（JSONL，一行一条）

```json
{
  "id": "q001",
  "query": "数据库连接池耗尽怎么排查",
  "knowledge_set_ids": [1],
  "relevant": [
    {"chunk_id": 123, "doc_name": "数据库连接池排查.md", "chunk_seq": 3}
  ]
}
```

- `id`：唯一，需与检索结果文件中的 `id` 一致。
- `knowledge_set_ids`：该问题允许检索的知识集；缺省时用 `--knowledge-set-ids`。
- `relevant`：人工标注的相关条目（golden）。`chunk_id` 优先；跨环境不稳定时用
  `(doc_name, chunk_seq)` 匹配。
- 建议覆盖：高频问题、近义/易混问题、错误码/版本号等精确匹配问题、跨文档多跳问题。

## 2. 采集与评分

```bash
# 在目标库上跑检索
python scripts/run_retrieval_eval.py collect --eval-set contracts/eval/cases.jsonl \
    --dsn "$OPS_DB_DSN" --knowledge-set-ids 1 --top-k 10 --out results.jsonl

# 计算指标并判定
python scripts/run_retrieval_eval.py score --eval-set contracts/eval/cases.jsonl \
    --results results.jsonl --top-k 10 --out eval_report.md
```

## 3. 口径与门槛

- **Recall@10**：每条 query 的相关条目被 top-10 召回的比例，取均值；门槛 **≥ 85%**。
- **引用正确率**：top-10 引用中命中相关条目的比例，取均值；门槛 **≥ 95%**。
- 匹配优先 `chunk_id`，其次 `(doc_name, chunk_seq)`；无引用时该条引用正确率记 0。
- 结果文件、评测集版本与报告一并归档；评测集变更需在报告中注明。

## 4. 维护

- 新增/修改文档导致段序号变化时，必须同步更新 `relevant` 的 `chunk_id` 或 `doc_name+chunk_seq`。
- 不在本目录提交真实业务敏感文本；评测集可使用脱敏后的等价问题。
- 引用正确率与 Recall 任一未达标即视为验收未通过，需先修检索/标注再复跑。
