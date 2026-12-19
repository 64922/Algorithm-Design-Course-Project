import {copyFileSync} from 'node:fs'
copyFileSync('dist/index.html','dist/RailMind.html')
for(let i=1;i<=6;i++)copyFileSync('dist/index.html','dist/Chat-'+i+'.html')
for(let i=1;i<=7;i++)copyFileSync('dist/index.html','dist/Plan-'+i+'.html')

for(const v of ['A','B','C'])copyFileSync('dist/index.html','dist/Compare-'+v+'.html')
for(const v of ['A','B','C'])copyFileSync('dist/index.html','dist/Trips-'+v+'.html')
for(const i of [2,3,4])copyFileSync('dist/index.html','dist/Studio-'+i+'.html')
