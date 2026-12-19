import {defineConfig} from 'vite'
import tailwind from '@tailwindcss/vite'
import {viteSingleFile} from 'vite-plugin-singlefile'

const apiProxy = {'/api': {target: 'http://127.0.0.1:8000', changeOrigin: false}}

export default defineConfig({
  plugins:[tailwind(),viteSingleFile()],
  build:{modulePreload:false},
  server:{host:'127.0.0.1',port:5173,strictPort:true,proxy:apiProxy},
  preview:{host:'127.0.0.1',port:5173,strictPort:true,proxy:apiProxy},
})
