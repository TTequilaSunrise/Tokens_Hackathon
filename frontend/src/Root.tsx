import { useEffect, useState } from 'react'
import App from './App.tsx'
import Story from './Story.tsx'

const DESK_HASH = '#/desk'

export default function Root() {
  const [inDesk, setInDesk] = useState(() => window.location.hash === DESK_HASH)

  useEffect(() => {
    const onHashChange = () => setInDesk(window.location.hash === DESK_HASH)
    window.addEventListener('hashchange', onHashChange)
    return () => window.removeEventListener('hashchange', onHashChange)
  }, [])

  const openDesk = () => {
    window.location.hash = DESK_HASH
    window.scrollTo(0, 0)
  }

  return inDesk ? <App /> : <Story onOpenDesk={openDesk} />
}
