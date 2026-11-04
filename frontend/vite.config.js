import { defineConfig } from 'vite'
import vue from '@vitejs/plugin-vue'
import fs from 'node:fs'
const version = fs.readFileSync(new URL('../VERSION', import.meta.url), 'utf8').trim()
const api = process.env.BJUT_DEV_API_URL
if (api && !/^http:\/\/127\.0\.0\.1:\d+$/.test(api)) throw new Error('BJUT_DEV_API_URL must be explicit loopback HTTP')
export default defineConfig({
 plugins:[vue(),{
  name:'root-product-version',
  configureServer(){if(!api)throw new Error('Set BJUT_DEV_API_URL to an isolated backend before starting dev')},
  transformIndexHtml(){return [{tag:'meta',attrs:{name:'bjut-product-version',content:version},injectTo:'head'}]},
  generateBundle(){this.emitFile({type:'asset',fileName:'build-info.json',source:JSON.stringify({version})})}
 }],
 server:{host:'127.0.0.1',port:5173,strictPort:true,proxy:api?{'/api':api}:{}},
 preview:{host:'127.0.0.1',port:4173,strictPort:true}
})
