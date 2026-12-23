"""内置岗位，保留已有自定义角色及其授权。"""
from alembic import op
from sqlalchemy import text

from backend.shared.common.ids import new_public_id

revision = "m4_0031_builtin_roles"
down_revision = "m4_0030_prompt_overrides"
branch_labels = depends_on = None

PROFILES = (
    ("AUDITOR", "审计员", "只读操作日志、跨用户会话及消息", ("audit:read",)),
    ("KNOWLEDGE_EDITOR", "知识库维护员", "维护全部知识库、文档和知识加工，含新增库",
     ("knowledge:read", "knowledge:manage")),
    ("CHAT_USER", "普通用户（对话）", "对话、附件、个人历史及已授权知识检索，无后台管理权限",
     ("agent:chat", "tool:knowledge:read")),
)


def _chat_resources(db):
    # 仅取当前发布版本的绑定，禁止用草稿或通配扩大访问范围。
    rows = db.execute(text("""
        SELECT r.snapshot_json FROM release_active_pointer p
        JOIN release_record r ON p.release_id = r.release_id
        WHERE p.object_type='ASSISTANT'
        ORDER BY p.activated_at DESC, p.pointer_id DESC
    """))
    for (snap,) in rows:
        if not snap or not snap.get("config_id"):
            continue
        cid = int(snap["config_id"])
        if not db.scalar(text("SELECT 1 FROM assistant_config WHERE config_id=:id AND status!='DISABLED'"), {"id": cid}):
            continue
        yield "ASSISTANT", "ASSISTANT", cid
        if snap.get("tool_set_id") is not None:
            yield "TOOL", "TOOL_SET", int(snap["tool_set_id"])
        for kid in sorted(set(map(int, snap.get("knowledge_set_ids") or []))):
            if db.scalar(text("SELECT 1 FROM knowledge_set WHERE ks_id=:id AND status='ACTIVE'"), {"id": kid}):
                yield "DATA", "KNOWLEDGE_SET", kid
        return


def upgrade():
    db = op.get_bind()
    db.execute(text("SET LOCAL lock_timeout='5s'"))
    for code, name, description, permissions in PROFILES:
        params = dict(code=code, name=name, description=description, actor=revision)
        if db.scalar(text("SELECT 1 FROM public.sys_role WHERE lower(code)=lower(:code)"), params):
            raise RuntimeError(f"内置角色编码 {code} 已占用，请核对后重试")
        params["id"] = db.scalar(text("""INSERT INTO public.sys_role
                (public_id,code,name,description,is_builtin,status,revision,created_at,updated_at,created_by,updated_by)
                VALUES (:uid,:code,:name,:description,true,'ACTIVE',1,CURRENT_TIMESTAMP,CURRENT_TIMESTAMP,:actor,:actor)
                RETURNING role_id"""), dict(params, uid=new_public_id()))
        db.execute(text("""INSERT INTO public.sys_role_permission(role_id,permission_code)
            VALUES (:id,:perm)"""), [dict(params, perm=p) for p in permissions])
        grants = []
        if code == "KNOWLEDGE_EDITOR":
            grants = [("DATA", "KNOWLEDGE_SET", None)]
        elif code == "CHAT_USER":
            grants = list(_chat_resources(db))
        for dim, kind, rid in grants:
            db.execute(text("""INSERT INTO public.resource_grant
                (subject_type,subject_id,grant_dim,resource_type,resource_id,status,created_at,updated_at,created_by,updated_by)
                VALUES ('ROLE',:id,:dim,:kind,:rid,'ACTIVE',CURRENT_TIMESTAMP,CURRENT_TIMESTAMP,:actor,:actor)
            """), dict(params, dim=dim, kind=kind, rid=rid))


def downgrade():
    raise RuntimeError("内置角色可能已经分配给用户，请使用升级前备份恢复")
