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
 if(!user)return <div className="page" style={{maxWidth:480,margin:'60px auto'}}><h1>AcademicTranslate</h1><p>个人文档与术语空间</p><form className="form-grid" onSubmit={submit}><h2>{register?'注册账户':'登录'}</h2><label>用户名<input required minLength={3} maxLength={64} autoComplete="username" value={username} onChange={e=>setUsername(e.target.value)}/></label>{register&&<label>姓名 / 昵称<input maxLength={80} value={name} onChange={e=>setName(e.target.value)}/></label>}<label>密码（至少 10 位）<input type="password" required minLength={10} maxLength={128} autoComplete={register?'new-password':'current-password'} value={password} onChange={e=>setPassword(e.target.value)}/></label>{error&&<p role="alert" className="error">{error}</p>}<button className="btn primary" disabled={busy}>{busy?'处理中…':register?'注册并登录':'登录'}</button><button type="button" className="btn" onClick={()=>{setRegister(!register);setError('')}}>{register?'已有账户，登录':'创建账户'}</button></form></div>
 return <Context.Provider value={{user,logout:()=>{void request('/api/auth/logout',{method:'POST'}).then(()=>{setUser(null);window.location.assign('/')}).catch(e=>window.alert(String(e)))}}}>{children}</Context.Provider>
}
