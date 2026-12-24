// Use the enrolled IAM SDK to acquire and bind a fresh proof on each process run.
import {readFileSync} from 'node:fs'
import {pathToFileURL} from 'node:url'
import {join} from 'node:path'

try {
  const env=process.env
  const sdk=name=>import(pathToFileURL(join(env.OPS_SDK,name)).href)
  const {loadIdentity,AgentClient}=await sdk('index.ts')
  const {invokeProxy}=await sdk('proxy.ts')
  const {identity,keys}=loadIdentity(env.OPS_IDENTITY,env.OPS_PASSWORD)
  const client=new AgentClient(identity,keys,env.OPS_DEV==='true')
  const tls={cert:readFileSync(env.OPS_CERT),key:readFileSync(env.OPS_KEY),ca:readFileSync(env.OPS_CA)}
  const call=JSON.parse(readFileSync(0,'utf8'))
  const routes=JSON.parse(env.OPS_BUSINESS_ROUTES||'{}')
  const mode=call.tool_id==='ticket' ? env.OPS_TICKET_MODE :
    call.tool_id==='passages' ? 'autonomous' : routes[call.tool_id]
  if(!['autonomous','on_behalf_of'].includes(mode) ||
    (call.execution_mode && call.execution_mode!==mode))throw Error()
  call.execution_mode=mode
  process.stdout.write(JSON.stringify(await invokeProxy(client,tls,call)))
} catch {
  process.exitCode=1
}
