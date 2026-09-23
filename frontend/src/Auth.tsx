import { createContext, useContext, useEffect, useState, type ReactNode } from 'react'
import { request } from './api'
type User = { id: string; username: string; display_name: string }
const Context = createContext<{user:User;logout:()=>void}>({user:{id:'',username:'',display_name:''},logout:()=>{}})
export const useAccount = () => useContext(Context)
export default function Auth({children}:{children:ReactNode}) {
 const [user,setUser]=useState<User|null>(null), [loading,setLoading]=useState(true)
 const [register,setRegister]=useState(false), [username,setUsername]=useState(''), [password,setPassword]=useState(''), [name,setName]=useState(''), [error,setError]=useState(''),[busy,setBusy]=useState(false)
 useEffect(()=>{void request<User>('/api/auth/me').then(setUser).catch(()=>{}).finally(()=>setLoading(false));const expired=()=>setUser(null);window.addEventListener('session-expired',expired);return()=>window.removeEventListener('session-expired',expired)},[])
 async function submit(e:React.FormEvent){e.preventDefault();setBusy(true);setError('');try{setUser(await request<User>('/api/auth/'+(register?'register':'login'),{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({username,password,display_name:name})}));setPassword('')}catch(e){setError(String(e))}finally{setBusy(false)}}
 if(loading)return <div className="page">正在加载账户…</div>
 if(!user)return <main className="auth-page"><div className="auth-layout">
  <section className="auth-intro"><div className="brand-mark">AT</div><p className="eyebrow">ACADEMIC TRANSLATE</p><h1>让专业知识<br/>跨越语言边界</h1><p>专业学术论文翻译智能体</p><div className="auth-features"><p>个人文档空间，专注自己的翻译任务</p><p>按需选择页码，保留原文排版</p><p>维护专属术语，让专业表达保持一致</p></div></section>
  <section className="auth-card"><h2>{register?'创建账户':'欢迎登录'}</h2><p className="muted">{register?'开启你的个人文档与术语空间':'登录后继续处理你的翻译任务'}</p><form className="auth-form" onSubmit={submit}>
   <label htmlFor="auth-username">用户名<input id="auth-username" required minLength={3} maxLength={64} autoComplete="username" placeholder="请输入用户名（至少 3 位）" value={username} disabled={busy} onChange={e=>setUsername(e.target.value)}/></label>
   {register&&<label htmlFor="auth-name">姓名 / 昵称<span className="muted small">选填，用于页面显示</span><input id="auth-name" maxLength={80} autoComplete="nickname" placeholder="请输入姓名或昵称" value={name} disabled={busy} onChange={e=>setName(e.target.value)}/></label>}
   <label htmlFor="auth-password">密码<input id="auth-password" type="password" required minLength={10} maxLength={128} autoComplete={register?'new-password':'current-password'} placeholder={register?'设置密码（至少 10 位）':'请输入密码'} value={password} disabled={busy} onChange={e=>setPassword(e.target.value)}/></label>
   {error&&<p role="alert" className="error notice">{error}</p>}
   <button className="btn primary auth-submit" disabled={busy}>{busy?'处理中…':register?'注册并登录':'登录'}</button>
   <p className="auth-switch">{register?'已有账户？':'还没有账户？'}<button type="button" className="text-button" disabled={busy} onClick={()=>{setRegister(!register);setError('');setPassword('')}}>{register?'立即登录':'创建账户'}</button></p>
  </form></section></div><footer className="auth-footer">AcademicTranslate · 个人文档与术语空间</footer></main>
 return <Context.Provider value={{user,logout:()=>{void request('/api/auth/logout',{method:'POST'}).then(()=>{setUser(null);window.location.assign('/')}).catch(e=>window.alert(String(e)))}}}>{children}</Context.Provider>
}
