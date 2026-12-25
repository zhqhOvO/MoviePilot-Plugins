import { computed } from 'vue'

export function unwrapApiResponse(response) {
  const body = response?.data ?? response
  return body?.data ?? body
}

export function usePluginApi(props) {
  const resolvedPluginId = computed(() => props.sourcePluginId || props.pluginId || 'strmlinkguard')

  function callApi(method, action) {
    if (typeof props.api?.[method] !== 'function') {
      throw new Error('当前 MoviePilot 前端未提供插件 API 调用能力')
    }
    const url = 'plugin/' + encodeURIComponent(resolvedPluginId.value) + '/' + action
    return props.api[method](url)
  }

  return {
    resolvedPluginId,
    async getStatus() {
      return unwrapApiResponse(await callApi('get', 'status'))
    },
    async startPreview() {
      return unwrapApiResponse(await callApi('post', 'preview'))
    },
    async startClean() {
      return unwrapApiResponse(await callApi('post', 'clean'))
    },
    async stopJob() {
      return unwrapApiResponse(await callApi('post', 'stop'))
    },
    async deleteRemoteDuplicates({ groupId, fileids }) {
      const query = new URLSearchParams({
        group_id: groupId,
        fileids_json: JSON.stringify(fileids),
        confirm: 'true',
      })
      return unwrapApiResponse(await callApi('post', 'remote-delete?' + query.toString()))
    },
    async sendTestNotification() {
      return unwrapApiResponse(await callApi('post', 'test-notification'))
    },
  }
}
