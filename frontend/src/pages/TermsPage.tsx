import { useEffect,useState } from 'react'
import { request } from '../api'
type Term={id:string;term:string}
export default function TermsPage(){
 const [terms,setTerms]=useState<Term[]>([]),[term,setTerm]=useState(''),[error,setError]=useState(''),[busy,setBusy]=useState(false),[editing,setEditing]=useState<string|null>(null)
 const refresh=()=>request<Term[]>('/api/terminology').then(setTerms)
 useEffect(()=>{void refresh().catch(e=>setError(String(e)))},[])
 async function add(e:React.FormEvent){e.preventDefault();setBusy(true);setError('');try{await request('/api/terminology'+(editing?'/'+editing:''),{method:editing?'PUT':'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({term})});setTerm('');setEditing(null);await refresh()}catch(e){setError(String(e))}finally{setBusy(false)}}
 async function remove(id:string){try{await request('/api/terminology/'+id,{method:'DELETE'});await refresh()}catch(e){setError(String(e))}}
 return <div className="page"><h1>我的术语库</h1><p>这些词汇保持原文，不翻译。区分大小写，优先匹配完整长词；每次开始翻译时保存快照，修改仅影响之后启动的任务。</p><p className="muted">保留英文可能增加排版长度；无法安全容纳时保留原段落并提示原因。</p><form onSubmit={add}><input aria-label="术语" value={term} required maxLength={200} onChange={e=>setTerm(e.target.value)}/><button className="btn primary" disabled={busy}>{editing?'保存修改':'添加术语'}</button>{editing&&<button type="button" className="btn" onClick={()=>{setEditing(null);setTerm('')}}>取消</button>}</form>{error&&<p className="error" role="alert">{error}</p>}<div className="table-card"><table><thead><tr><th>保留原文</th><th>操作</th></tr></thead><tbody>{terms.map(t=><tr key={t.id}><td>{t.term}</td><td><button className="btn" onClick={()=>{setEditing(t.id);setTerm(t.term)}}>编辑</button><button className="btn danger" onClick={()=>void remove(t.id)}>删除</button></td></tr>)}</tbody></table></div></div>
}
