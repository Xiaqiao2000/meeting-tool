import { createApp } from 'vue'
import App from './App.vue'
import router from './router'

import './styles/tokens.css'
import './styles/ui-kit.css'
import './styles/app.css'
import './styles/modern.css'

// Chrome 80 knows grid gap, so CSS.supports('gap: 1px') cannot detect flex gap.
const probe = document.createElement('div')
probe.style.cssText = 'position:absolute;visibility:hidden;display:flex;flex-direction:column;row-gap:1px'
probe.append(document.createElement('div'), document.createElement('div'))
document.body.appendChild(probe)
document.documentElement.classList.toggle('no-flex-gap', probe.scrollHeight !== 1)
probe.remove()

const app = createApp(App)
app.use(router)
app.mount('#app')
