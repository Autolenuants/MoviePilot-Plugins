import { ref } from "vue"
import { createApiClient } from "./client"

export function usePlugin(props) {
  const api = createApiClient(
    () => props.api,
    () => props.pluginId,
  )
  const busy = ref(false)
  const message = ref("")
  const error = ref(false)

  async function run(action) {
    if (busy.value) return
    busy.value = true
    message.value = ""
    error.value = false
    try {
      const result = await action()
      if (result?.success === false) throw new Error(result.message || "操作失败")
      message.value = result?.message || ""
      return result
    } catch (err) {
      error.value = true
      message.value = err?.response?.data?.detail || err.message || "请求失败"
    } finally {
      busy.value = false
    }
  }
  return { api, busy, message, error, run }
}
