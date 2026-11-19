import React from 'react'
import ReactDOM from 'react-dom/client'
import { BrowserRouter } from 'react-router-dom'
import { BASE_PATH } from './utils/basePath' // CDR-HOST
import '@xyflow/react/dist/style.css'
import App from './App'
import { loadProfile } from './api/client'
import './styles.css'

// The display zone and label (from GET /api/profile) come from the API before the first render.
loadProfile().finally(() => {
  ReactDOM.createRoot(document.getElementById('root') as HTMLElement).render(
    <React.StrictMode>
      <BrowserRouter basename={BASE_PATH || undefined}>{/* CDR-HOST: served under /cdr-ui/ */}
        <App />
      </BrowserRouter>
    </React.StrictMode>,
  )
})
