import { createApp } from 'vue'
import {
  ElButton, ElDialog, ElForm, ElFormItem, ElInput, ElOption, ElPopover, ElRadio, ElRadioGroup, ElSelect, ElSwitch, ElTable, ElTableColumn, ElTag,
} from 'element-plus'
import 'element-plus/dist/index.css'
import App from './App.vue'
import './style.css'

const app = createApp(App)
for (const component of [ElButton, ElDialog, ElForm, ElFormItem, ElInput, ElOption, ElPopover, ElRadio, ElRadioGroup, ElSelect, ElSwitch, ElTable, ElTableColumn, ElTag]) {
  app.component(component.name, component)
}
app.mount('#app')
