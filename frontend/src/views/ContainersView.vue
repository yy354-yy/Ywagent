<script setup lang="ts">
import { computed, onMounted, reactive, ref } from 'vue'
import BaseButton from '@/components/ui/BaseButton.vue'
import BaseDrawer from '@/components/ui/BaseDrawer.vue'
import BaseInput from '@/components/ui/BaseInput.vue'
import BaseTable, { type TableColumn } from '@/components/ui/BaseTable.vue'
import MoreActions from '@/components/ui/MoreActions.vue'
import ErrorState from '@/components/ui/ErrorState.vue'
import { addContainerVersion, createContainerProject, createDeployment, createDeployEnvironment, createDeployTemplate, fetchContainerProjects, fetchDeployEnvironments, fetchDeployTemplates, fetchDeployments, requestDeploymentCancel, rollbackDeployment, startDeployment, type AdminRow } from '@/api/endpoints'

type Tab = 'projects'|'deployments'|'environments'|'templates'
const tab = ref<Tab>('projects'), loading = ref(false), error = ref(''), notice = ref('')
const projects = ref<AdminRow[]>([]), deployments = ref<AdminRow[]>([]), environments = ref<AdminRow[]>([]), templates = ref<AdminRow[]>([])
const tabs: Array<{key:Tab;label:string}> = [{key:'projects',label:'镜像项目'},{key:'deployments',label:'部署记录'},{key:'environments',label:'部署环境'},{key:'templates',label:'部署模板'}]
const rows = computed(() => ({projects:projects.value,deployments:deployments.value,environments:environments.value,templates:templates.value}[tab.value]))
const columns = computed<TableColumn[]>(() => ({
  projects:[{key:'code',title:'项目编码',mono:true},{key:'name',title:'项目名称'},{key:'registryUrl',title:'镜像仓库'},{key:'status',title:'状态'},{key:'actions',title:'操作',width:'110px'}],
  deployments:[{key:'bizNo',title:'发布单号',mono:true},{key:'projectId',title:'项目 ID',mono:true},{key:'environmentId',title:'环境 ID',mono:true},{key:'status',title:'状态'},{key:'createdAt',title:'创建时间',mono:true},{key:'actions',title:'操作',width:'260px'}],
  environments:[{key:'code',title:'环境编码',mono:true},{key:'name',title:'环境名称'},{key:'executorIdentity',title:'执行身份'},{key:'status',title:'状态'}],
  templates:[{key:'code',title:'模板编码',mono:true},{key:'version',title:'版本',mono:true},{key:'status',title:'状态'},{key:'createdAt',title:'创建时间',mono:true}],
}[tab.value]))
const message=(e:unknown,f:string)=>e instanceof Error?e.message:f
const idOf=(row:AdminRow)=>Number(row.deploymentId??row.projectId??row.id)
async function load(){loading.value=true;error.value='';try{const [p,d,e,t]=await Promise.all([fetchContainerProjects(),fetchDeployments(),fetchDeployEnvironments(),fetchDeployTemplates()]);projects.value=p;deployments.value=d;environments.value=e;templates.value=t}catch(e){error.value=message(e,'容器发布配置加载失败')}finally{loading.value=false}}
onMounted(load)

const open=ref(false),saving=ref(false)
const form=reactive({code:'',name:'',registryUrl:'',executorIdentity:'',projectId:'',versionId:'',environmentId:'',templateId:'',content:'{\n  "strategy": "rolling",\n  "health_check": "/healthz"\n}'})
function begin(){form.code='';form.name='';form.registryUrl='';form.executorIdentity='';open.value=true}
async function save(){saving.value=true;try{if(tab.value==='projects')await createContainerProject({code:form.code,name:form.name,registryUrl:form.registryUrl});else if(tab.value==='deployments')await createDeployment({projectId:Number(form.projectId),versionId:Number(form.versionId),environmentId:Number(form.environmentId),templateId:Number(form.templateId)});else if(tab.value==='environments')await createDeployEnvironment({code:form.code,name:form.name,executorIdentity:form.executorIdentity,constraints:{}});else if(tab.value==='templates')await createDeployTemplate({code:form.code,content:JSON.parse(form.content) as Record<string,unknown>});notice.value=tab.value==='deployments'?'部署单已创建，等待审批或启动':'配置已保存';open.value=false;await load()}catch(e){notice.value=message(e,'保存失败')}finally{saving.value=false}}
async function addVersion(row:AdminRow){const versionTag=prompt('输入版本标签，如 v1.2.0');if(!versionTag)return;const imageDigest=prompt('输入镜像摘要 sha256:...');if(!imageDigest)return;try{await addContainerVersion(idOf(row),{versionTag,imageDigest});notice.value='镜像版本已登记'}catch(e){notice.value=message(e,'版本登记失败')}}
async function act(row:AdminRow,action:'start'|'cancel'|'rollback'){try{const id=idOf(row);if(action==='start')await startDeployment(id);else if(action==='cancel')await requestDeploymentCancel(id);else{const reason=prompt('填写回滚原因')??'';await rollbackDeployment(id,reason)}notice.value={start:'部署已启动',cancel:'取消申请已提交',rollback:'回滚已触发'}[action];await load()}catch(e){notice.value=message(e,'操作失败')}}
</script>

<template>
  <div class="page">
    <header class="head"><div><p class="kicker">系统配置 · 2-4</p><h1>容器管理</h1><p>统一管理镜像项目、部署环境、发布模板与部署状态机</p></div><BaseButton type="primary" @click="begin">{{ tab==='deployments'?'创建部署':`新建${tabs.find(x=>x.key===tab)?.label}` }}</BaseButton></header>
    <div class="tabs"><button v-for="item in tabs" :key="item.key" :class="{active:tab===item.key}" @click="tab=item.key">{{ item.label }}<span>{{ ({projects:projects.length,deployments:deployments.length,environments:environments.length,templates:templates.length} as Record<Tab,number>)[item.key] }}</span></button></div>
    <div class="toolbar"><BaseButton @click="load">刷新</BaseButton><span>发布操作遵循审批、启动、健康检查、完成或回滚状态机</span><strong v-if="notice">{{ notice }}</strong></div>
    <ErrorState v-if="error" :text="error" @retry="load" /><BaseTable v-else :columns="columns" :rows="rows" :loading="loading" row-key="id"><template #cell-actions="{row}"><div class="actions" v-if="tab==='projects'"><BaseButton @click="addVersion(row as AdminRow)">添加版本</BaseButton></div><div class="actions" v-else-if="tab==='deployments'"><BaseButton @click="act(row as AdminRow,'start')">启动</BaseButton><BaseButton @click="act(row as AdminRow,'cancel')">申请取消</BaseButton><MoreActions :actions="[{ label: '回滚', danger: true, onClick: () => act(row as AdminRow,'rollback') }]" /></div></template></BaseTable>
    <BaseDrawer v-model:open="open" :title="`新建${tabs.find(x=>x.key===tab)?.label}`" :width="560"><div class="form"><BaseInput v-model="form.code" label="编码" />
      <template v-if="tab==='projects'"><BaseInput v-model="form.name" label="名称" /><BaseInput v-model="form.registryUrl" label="镜像仓库地址" placeholder="registry.example.com/team/app" /></template>
      <template v-else-if="tab==='deployments'"><div class="grid"><BaseInput v-model="form.projectId" label="项目 ID" /><BaseInput v-model="form.versionId" label="版本 ID" /></div><div class="grid"><BaseInput v-model="form.environmentId" label="环境 ID" /><BaseInput v-model="form.templateId" label="模板 ID" /></div></template>
      <template v-else-if="tab==='environments'"><BaseInput v-model="form.name" label="名称" /><BaseInput v-model="form.executorIdentity" label="执行身份" placeholder="deploy-prod" /></template>
      <label v-else class="field"><span>模板内容（JSON）</span><textarea v-model="form.content" rows="12" /></label>
    </div><template #footer><BaseButton @click="open=false">取消</BaseButton><BaseButton type="primary" :loading="saving" @click="save">保存</BaseButton></template></BaseDrawer>
  </div>
</template>

<style scoped>.page{width:100%;padding:28px 32px 32px}.head{display:flex;align-items:flex-end;justify-content:space-between;gap:24px}.kicker{color:var(--acc);font:12px/1 var(--font-mono);margin-bottom:8px}h1{font-size:28px;line-height:1.15;font-weight:500}.head p:last-child{margin-top:8px;color:var(--txt-2);font-size:13px}.tabs{display:flex;gap:4px;margin-top:28px;border-bottom:1px solid var(--line)}.tabs button{height:40px;padding:0 14px;border:0;border-bottom:2px solid transparent;background:none;color:var(--txt-2);cursor:pointer}.tabs button.active{color:var(--txt);border-bottom-color:var(--acc)}.tabs span{margin-left:8px;color:var(--txt-3);font:11px var(--font-mono)}.toolbar{height:64px;display:flex;align-items:center;gap:12px;color:var(--txt-3);font-size:12px}.toolbar strong{margin-left:auto;color:var(--ok);font-weight:400}.form{display:flex;flex-direction:column;gap:16px}.grid{display:grid;grid-template-columns:1fr 1fr;gap:12px}.actions{display:flex;gap:6px;flex-wrap:wrap}.field{display:flex;flex-direction:column;gap:6px;color:var(--txt-2);font-size:12px}.field textarea{padding:12px;border:1px solid var(--line);border-radius:10px;background:var(--panel-2);color:var(--txt);font:12px/1.6 var(--font-mono);resize:vertical}</style>
