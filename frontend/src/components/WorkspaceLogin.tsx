import { useState } from 'react'
import { Alert, Button, ConfigProvider, Form, Input, Modal, Space } from 'antd'
import zhCN from 'antd/locale/zh_CN'

export type LoginMode = 'account' | 'register' | 'legacy'

export default function WorkspaceLogin({ initialMode, onClose, onSuccess }: {
  initialMode: LoginMode
  onClose: () => void
  onSuccess: () => void
}) {
  const [loginPending, setLoginPending] = useState(false)
  const [loginError, setLoginError] = useState('')
  const [loginMode, setLoginMode] = useState<LoginMode>(initialMode)

  function changeLoginMode(mode: typeof loginMode) {
    setLoginError('')
    setLoginMode(mode)
  }

  async function signIn({ username, password, confirmation }: { username: string; password: string; confirmation?: string }) {
    if (loginMode === 'register' && password !== confirmation) {
      setLoginError('两次输入的密码不一致。')
      return
    }
    setLoginPending(true)
    setLoginError('')
    try {
      let response: Response
      if (loginMode === 'legacy') {
        const credentials = new TextEncoder().encode(`${username}:${password}`)
        const authorization = btoa(Array.from(credentials, (byte) => String.fromCharCode(byte)).join(''))
        response = await fetch('/login', { method: 'POST', headers: { Authorization: `Basic ${authorization}` } })
      } else {
        response = await fetch(`/login/${loginMode}`, {
          method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ username, password }),
        })
      }
      if (response.status === 204) {
        onSuccess()
        return
      }
      const result = await response.json().catch(() => ({}))
      setLoginError(typeof result.detail === 'string' && loginMode !== 'legacy'
        ? result.detail : response.status === 401 ? '用户名或密码错误。' : '暂时无法进入个人工作台。')
    } catch {
      setLoginError('暂时无法连接，请重试。')
    } finally {
      setLoginPending(false)
    }
  }

  return (
    <ConfigProvider locale={zhCN}>
      <Modal title={loginMode === 'register' ? '注册个人工作台' : '登录个人工作台'} open footer={null} destroyOnClose
        onCancel={onClose}>
        <Form key={loginMode} layout="vertical" onFinish={signIn} preserve={false}>
          {loginError && <Alert type="error" message={loginError} showIcon />}
          <Form.Item label="用户名" name="username" rules={[{ required: true }]}>
            <Input autoComplete="username" maxLength={loginMode === 'legacy' ? 128 : 32} />
          </Form.Item>
          <Form.Item label="密码" name="password" rules={[{ required: true, min: loginMode === 'register' ? 12 : 1 }]}>
            <Input.Password autoComplete={loginMode === 'register' ? 'new-password' : 'current-password'}
              maxLength={loginMode === 'legacy' ? 256 : 128} />
          </Form.Item>
          {loginMode === 'register' && <Form.Item label="确认密码" name="confirmation" rules={[{ required: true }]}>
            <Input.Password autoComplete="new-password" maxLength={128} />
          </Form.Item>}
          <Space wrap>
            <Button htmlType="submit" type="primary" loading={loginPending}>{loginMode === 'register' ? '注册' : '登录'}</Button>
            {loginMode !== 'account' && <Button type="link" disabled={loginPending} onClick={() => changeLoginMode('account')}>账号登录</Button>}
            {loginMode === 'account' && <Button type="link" disabled={loginPending} onClick={() => changeLoginMode('legacy')}>原有账号登录</Button>}
          </Space>
        </Form>
      </Modal>
    </ConfigProvider>
  )
}
