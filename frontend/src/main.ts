import { createApp } from 'vue'
import App from './App.vue'
import router from './router'

import './styles/tokens.css'
import './styles/ui-kit.css'
import './styles/app.css'
import './styles/modern.css'

const app = createApp(App)
app.use(router)
app.mount('#app')
