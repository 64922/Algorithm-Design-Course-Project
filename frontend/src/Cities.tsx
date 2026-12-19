import * as Dialog from '@radix-ui/react-dialog'
import { X, ArrowUpRight } from 'lucide-react'
import photos from './assets/cities/photos.json'

const files = import.meta.glob<string>('./assets/cities/*.jpg', {
  eager: true, query: '?url', import: 'default'
})

export function cityImage(city:string){
  const photo=photos.find(p=>p.city===city)
  return photo && {...photo,src:files['./assets/cities/'+photo.file]}
}

export function CityPhoto({city, compact=false}: {city:string, compact?:boolean}) {
  const photo = cityImage(city)
  if (!photo) return null
  const src = photo.src
  const title = city+' · '+photo.place
  return <Dialog.Root>
    <Dialog.Trigger className={'viewCity'+(compact?' compact':'')} aria-label={'查看'+title}>
      <img src={src} alt={title} data-city={city}/>
      <span><strong>{city}</strong>{!compact && photo.place}</span>
      <ArrowUpRight/>
    </Dialog.Trigger>
    <Dialog.Portal>
      <Dialog.Overlay className="overlay"/>
      <Dialog.Content className="printCity">
        <div className="flex items-center justify-between">
          <Dialog.Title>{title}</Dialog.Title>
          <Dialog.Close aria-label="关闭照片"><X/></Dialog.Close>
        </div>
        <img src={src} alt={title}/>
        <Dialog.Description>
          <a target="_blank" rel="noreferrer" href={photo.source}>{photo.author} · Wikimedia Commons ↗</a>
          <a target="_blank" rel="noreferrer" href={photo.link}>{photo.license} ↗</a>
        </Dialog.Description>
      </Dialog.Content>
    </Dialog.Portal>
  </Dialog.Root>
}

export function CityGallery(){
  return <section>
    <h3>城市影集　<small>沿途 {photos.length} 城</small></h3>
    <div className="cityGrid">{photos.map(p=><CityPhoto key={p.city} city={p.city}/>)}</div>
  </section>
}
