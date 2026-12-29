// Independent test fixture. No production configuration or service patches.
import {existsSync} from 'node:fs'
import {pathToFileURL} from 'node:url'
import {resolve,join} from 'node:path'
import {createInterface} from 'node:readline'
import {randomUUID} from 'node:crypto'
const root = resolve(process.argv[2])
const load = (name:string) => import(pathToFileURL(join(root, name)).href)
if (resolve('.')===root) throw Error('must run outside the source tree')
process.env.WB_PG_BIN=join(root, 'node_modules/@embedded-postgres/windows-x64/native/bin')
const {cluster,port}=await load('ops/postgres.ts')
const {Store}=await load('packages/db/store.ts')
const {seed}=await load('ops/seed.ts')
const {application}=await load('apps/server/http.ts')
const pg=await cluster('test-teahouse')
let db:any, app:any
try {
  const url=await pg.database('wb_run_'+Date.now())
  if(!['localhost','127.0.0.1'].includes(new URL(url).hostname)) throw Error('test database must be local')
  db=new Store(url,'lab-'+randomUUID(),{})
  await db.migrate()
  await seed(db)
  const n=await port()
  const origin='http://127.0.0.1:'+n
  app=await application({db, origin, demo:true})
  await app.listen({host:'127.0.0.1',port:n})
  const lines=createInterface({input:process.stdin})
  console.log('LAB-READY '+origin)
  for await (const line of lines) if (line==='stop') break
} finally {
  try { await app?.close() } finally {
    try { await db?.close() } finally {pg.stop()}
  }
  if(existsSync(join(pg.root,"db","postmaster.pid"))) throw Error("test database is still running")
  console.log('LAB-CLOSED')
}
