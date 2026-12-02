// PROTOTYPE, throwaway
import http from 'k6/http';import {check} from 'k6';
export const options={discardResponseBodies:true,summaryTrendStats:['min','med','p(95)','p(99)','max'],
 scenarios:{s:{executor:'constant-arrival-rate',rate:+__ENV.RATE,timeUnit:'1s',duration:__ENV.DUR,preAllocatedVUs:+(__ENV.VUS||1000),maxVUs:+(__ENV.VUS||1000)}}};
export default function(){const r=http.get(__ENV.URL);if(__ENV.CHECK!=='0')check(r,{ok:x=>x.status===200});}
export function handleSummary(d){return {[__ENV.OUT]:JSON.stringify(d)}}
