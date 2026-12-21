import { useEffect,useState,useRef } from 'react'
import { request } from '../../system/http'
type Term={id:string;term:string}
export default function TermsPage(){
 const [terms,setTerms]=useState<Term[]>([]),[term,setTerm]=useState(''),[error,setError]=useState(''),[busy,setBusy]=useState(false),[editing,setEditing]=useState<string|null>(null)
 const [query,setQuery]=useState(''),[loading,setLoading]=useState(true)
 const input=useRef<HTMLInputElement>(null)
 const filtered=terms.filter(t=>t.term.toLowerCase().includes(query.toLowerCase()))
 const refresh=()=>request<Term[]>('/api/terminology').then(setTerms)
 useEffect(()=>{void refresh().catch(e=>setError(String(e))).finally(()=>setLoading(false))},[])
 async function add(e:React.FormEvent){e.preventDefault();setBusy(true);setError('');try{await request('/api/terminology'+(editing?'/'+editing:''),{method:editing?'PUT':'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({term})});setTerm('');setEditing(null);await refresh()}catch(e){setError(String(e))}finally{setBusy(false)}}
 async function remove(id:string){if(!window.confirm('确定删除此术语？'))return;setBusy(true);setError('');try{await request('/api/terminology/'+id,{method:'DELETE'});if(editing===id){setEditing(null);setTerm('')}await refresh()}catch(e){setError(String(e))}finally{setBusy(false)}}
 return <div className="page terms-page">
  <div className="page-header"><div><h1>我的术语库</h1><p className="muted">保存专业词汇，让产品名称、缩写与专有名词在译文中保持原文。</p></div><span className="model-pill">共 {terms.length} 个术语</span></div>
  {error&&<p className="error notice" role="alert">{error}</p>}
  <div className="terms-layout"><section className="card term-editor"><h2>{editing?'编辑术语':'添加术语'}</h2>
   <form onSubmit={add}><label htmlFor="term-input">保留原文的词汇<input id="term-input" ref={input} value={term} required maxLength={200} disabled={busy} placeholder="例如 Virtuoso、ADC" onChange={e=>setTerm(e.target.value)}/></label><span className="muted small">每次添加一个词汇或完整短语</span><button className="btn primary" disabled={busy||!term.trim()}>{busy?'处理中…':editing?'保存修改':'添加术语'}</button>{editing&&<button type="button" className="btn" disabled={busy} onClick={()=>{setEditing(null);setTerm('')}}>取消编辑</button>}</form>
   <div className="term-help"><h3>使用说明</h3><p>术语区分大小写，匹配后保持原文，不参与翻译。</p><p>修改仅对之后启动的翻译任务生效，已有任务不受影响。</p></div>
  </section><section className="table-card terms-list" aria-label="已保存的术语" aria-busy={loading}>
   <div className="terms-list-toolbar"><h2>已保存术语 <span className="count">{filtered.length}</span></h2><label className="terms-search"><input aria-label="搜索术语" type="search" placeholder="搜索术语" value={query} onChange={e=>setQuery(e.target.value)}/></label></div>
   {loading?<div className="empty-state" role="status">正在加载术语…</div>:filtered.length?<table><thead><tr><th scope="col">保留原文</th><th scope="col">操作</th></tr></thead><tbody>{filtered.map(t=><tr key={t.id}><td>{t.term}</td><td><div className="ops"><button className="btn" disabled={busy} aria-label={`编辑 ${t.term}`} onClick={()=>{setEditing(t.id);setTerm(t.term);input.current?.focus()}}>编辑</button><button className="btn danger" disabled={busy} aria-label={`删除 ${t.term}`} onClick={()=>void remove(t.id)}>删除</button></div></td></tr>)}</tbody></table>:<div className="empty-state"><h2>{query?'没有找到匹配的术语':'还没有添加术语'}</h2><p className="muted">{query?'试试其他关键词。':'添加需要保留原文的词汇，建立你的个人术语库。'}</p></div>}
  </section></div>
 </div>
}
