"use client";
import { useState } from "react";

type Scalar = number | string | boolean | null;
export type Rule = {op:string;path?:string;value?:Scalar;rules?:Rule[]};
const names:Record<string,string>={eq:"等于",ne:"不等于",exists:"存在",lt:"小于",lte:"小于等于",gt:"大于",gte:"大于等于",and:"全部满足",or:"任一满足"};
const leaf=():Rule=>({op:"eq",path:"",value:""});

function Clause({rule,change,depth}:{rule:Rule;change:(r:Rule)=>void;depth:number}){
  const group=rule.op==="and"||rule.op==="or";
  const kind=rule.value===null?"null":typeof rule.value;
  return <fieldset><select aria-label="比较方式" value={rule.op} onChange={e=>{
    const op=e.target.value;
    change(op==="and"||op==="or"?{op,rules:group?rule.rules:[rule]}:
      {op,path:rule.path||"",...(op==="exists"?{}:{value:["lt","lte","gt","gte"].includes(op)?0:rule.value??""})});
  }}>{Object.entries(names).filter(([op])=>depth<4||!["and","or"].includes(op)).map(([op,label])=><option key={op} value={op}>{label}</option>)}</select>
  {group?<>{rule.rules?.map((child,i)=><div key={i}><Clause rule={child} depth={depth+1} change={next=>change({...rule,rules:rule.rules?.map((r,j)=>j===i?next:r)})}/>
    {(rule.rules?.length||0)>1&&<button type="button" onClick={()=>change({...rule,rules:rule.rules?.filter((_,j)=>j!==i)})}>移除此条件</button>}</div>)}
    <button type="button" disabled={(rule.rules?.length||0)>=12} onClick={()=>change({...rule,rules:[...(rule.rules||[]),leaf()]})}>添加条件</button></>:
    <><input aria-label="字段路径" placeholder="例如 result.approved" required value={rule.path||""} onChange={e=>change({...rule,path:e.target.value})}/>
    {rule.op!=="exists"&&<>{["eq","ne"].includes(rule.op)&&<select aria-label="值类型" value={kind} onChange={e=>change({...rule,value:({string:"",number:0,boolean:false,null:null})[e.target.value]})}>{Object.entries({string:"文字",number:"数字",boolean:"布尔值",null:"空值"}).map(([v,label])=><option value={v} key={v}>{label}</option>)}</select>}
    {kind==="boolean"?<select aria-label="布尔值" value={String(rule.value)} onChange={e=>change({...rule,value:e.target.value==="true"})}><option>true</option><option>false</option></select>:kind!=="null"&&<input aria-label="比较值" type={kind==="number"?"number":"text"} step="any" value={String(rule.value??"")} onChange={e=>change({...rule,value:kind==="number"?Number(e.target.value):e.target.value})}/>}</>}</>}
  </fieldset>;
}

export function ConditionEditor({initial,text}:{initial?:Rule;text:string}){
  const [structured,setStructured]=useState(!!initial || !text);
  const [rule,update]=useState<Rule>(initial||leaf);
  return <><label>判断方式<select value={structured?"rule":"text"} onChange={e=>setStructured(e.target.value==="rule")}><option value="text">包含文字</option><option value="rule">结构化字段</option></select></label>
    {structured?<><Clause rule={rule} change={update} depth={1}/><input type="hidden" name="condition" value={JSON.stringify(rule)}/><details><summary>规则预览</summary><pre>{JSON.stringify(rule,null,2)}</pre></details></>:<label>匹配上游结果中的文字<textarea required name="text" defaultValue={text}/></label>}</>;
}
