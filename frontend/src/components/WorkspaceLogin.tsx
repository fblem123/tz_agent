import { useEffect, useState } from 'react'
import { Alert, Button, ConfigProvider, Form, Input, Modal, Space } from 'antd'
import zhCN from 'antd/locale/zh_CN'

export type LoginMode = 'account' | 'register' | 'reset' | 'legacy'

type Credentials = {
  identifier: string
  code?: string
  password: string
  confirmation?: string
}

async function responseMessage(response: Response, fallback: string) {
  const result = await response.json().catch(() => ({}))
  return typeof result.detail === 'string' ? result.detail : fallback
}

export default function WorkspaceLogin({ initialMode, onClose, onSuccess }: {
  initialMode: LoginMode
  onClose: () => void
  onSuccess: () => void
}) {
  const [form] = Form.useForm<Credentials>()
  const [loginPending, setLoginPending] = useState(false)
  const [loginError, setLoginError] = useState('')
  const [loginMode, setLoginMode] = useState<LoginMode>(initialMode)
  const [codeSending, setCodeSending] = useState(false)
  const [codeMessage, setCodeMessage] = useState('')
  const [cooldownUntil, setCooldownUntil] = useState(0)
  const [secondsLeft, setSecondsLeft] = useState(0)
  const registering = loginMode === 'register'
  const resetting = loginMode === 'reset'
  const verifying = registering || resetting
  const legacy = loginMode === 'legacy'

  useEffect(() => {
    if (!cooldownUntil) return
    function refreshCooldown() {
      setSecondsLeft(Math.max(0, Math.ceil((cooldownUntil - Date.now()) / 1000)))
      if (Date.now() >= cooldownUntil) setCooldownUntil(0)
    }
    const timer = window.setInterval(refreshCooldown, 1000)
    refreshCooldown()
    return () => window.clearInterval(timer)
  }, [cooldownUntil])

  function changeLoginMode(mode: LoginMode) {
    form.resetFields()
    setLoginError('')
    setCodeMessage('')
    setCooldownUntil(0)
    setSecondsLeft(0)
    setLoginMode(mode)
  }

  async function sendCode() {
    if (codeSending || secondsLeft > 0) return
    setCodeSending(true)
    setLoginError('')
    setCodeMessage('')
    try {
      const { identifier } = await form.validateFields(['identifier']).catch(() => ({ identifier: '' }))
      if (!identifier) return
      const response = await fetch(`/login/${loginMode}/code`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ email: identifier.trim() }),
      })
      if (response.status === 204) {
        setCooldownUntil(Date.now() + 60_000)
        setSecondsLeft(60)
        setCodeMessage(resetting ? '如果该邮箱已注册，你将收到重置验证码。' : '如果邮箱可注册，验证码已发送，请查收。')
      } else {
        setLoginError(await responseMessage(response, '验证码发送失败，请稍后重试。'))
      }
    } catch {
      setLoginError('暂时无法连接，请重试。')
    } finally {
      setCodeSending(false)
    }
  }

  async function signIn({ identifier, password, code, confirmation }: Credentials) {
    if (verifying && password !== confirmation) {
      setLoginError('两次输入的密码不一致。')
      return
    }
    const account = identifier.trim()
    setLoginPending(true)
    setLoginError('')
    try {
      let response: Response
      if (legacy) {
        const credentials = new TextEncoder().encode(`${account}:${password}`)
        const authorization = btoa(Array.from(credentials, (byte) => String.fromCharCode(byte)).join(''))
        response = await fetch('/login', { method: 'POST', headers: { Authorization: `Basic ${authorization}` } })
      } else {
        const payload = verifying ? { email: account, password, code }
          : account.includes('@') ? { email: account, password } : { username: account, password }
        response = await fetch(`/login/${loginMode}`, {
          method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(payload),
        })
      }
      if (response.status === 204) {
        if (resetting) {
          changeLoginMode('account')
          setCodeMessage('密码已重置，请使用新密码登录。')
        } else {
          onSuccess()
        }
        return
      }
      setLoginError(legacy
        ? response.status === 401 ? '用户名或密码错误。' : '暂时无法进入个人工作台。'
        : await responseMessage(response, '暂时无法进入个人工作台。'))
    } catch {
      setLoginError('暂时无法连接，请重试。')
    } finally {
      setLoginPending(false)
    }
  }

  return (
    <ConfigProvider locale={zhCN}>
      <Modal title={resetting ? '重置密码' : registering ? '注册个人工作台' : '登录个人工作台'} open footer={null} destroyOnClose
        onCancel={onClose}>
        <Form form={form} key={loginMode} layout="vertical" onFinish={signIn} preserve={false}
          onValuesChange={(changed: Partial<Credentials>) => {
            if (verifying && 'identifier' in changed) {
              form.setFieldValue('code', undefined)
              setCodeMessage('')
            }
          }}>
          {loginError && <Alert type="error" message={loginError} showIcon />}
          {codeMessage && <Alert type="success" message={codeMessage} showIcon role="status" />}
          <Form.Item label={verifying ? '邮箱' : legacy ? '用户名' : '邮箱或用户名'} name="identifier"
            rules={verifying
              ? [{ required: true, type: 'email', transform: (value: string | undefined) => value?.trim(), message: '请填写有效的邮箱地址。' }]
              : [{ required: true, whitespace: true }]}>
            <Input type={verifying ? 'email' : 'text'} autoComplete={verifying ? 'email' : 'username'}
              maxLength={legacy ? 128 : 254} disabled={codeSending} />
          </Form.Item>
          {verifying && <>
            <Form.Item>
              <Button loading={codeSending} disabled={loginPending || secondsLeft > 0} onClick={() => void sendCode()}>
                {secondsLeft > 0 ? `${secondsLeft} 秒后可重发` : '发送验证码'}
              </Button>
            </Form.Item>
            <Form.Item label="邮箱验证码" name="code"
              rules={[{ required: true, pattern: /^[0-9]{6}$/, message: '请输入六位邮箱验证码。' }]}>
              <Input autoComplete="one-time-code" inputMode="numeric" maxLength={6} />
            </Form.Item>
          </>}
          <Form.Item label={resetting ? '新密码' : '密码'} name="password" rules={[
            { required: true, message: '请输入密码。' },
            ...(verifying ? [{ min: 8, max: 12, message: '请输入 8 至 12 个字符的密码。' }] : []),
          ]}>
            <Input.Password autoComplete={verifying ? 'new-password' : 'current-password'}
              maxLength={legacy ? 256 : 128} />
          </Form.Item>
          {verifying && <Form.Item label="确认密码" name="confirmation" rules={[{ required: true }]}>
            <Input.Password autoComplete="new-password" maxLength={128} />
          </Form.Item>}
          <Space wrap>
            <Button htmlType="submit" type="primary" loading={loginPending} disabled={codeSending}>{resetting ? '重置密码' : registering ? '注册' : '登录'}</Button>
            {loginMode !== 'account' && <Button type="link" disabled={loginPending || codeSending} onClick={() => changeLoginMode('account')}>账号登录</Button>}
            {loginMode === 'account' && <Button type="link" disabled={loginPending} onClick={() => changeLoginMode('reset')}>忘记密码</Button>}
            {loginMode === 'account' && <Button type="link" disabled={loginPending} onClick={() => changeLoginMode('legacy')}>原有账号登录</Button>}
          </Space>
        </Form>
      </Modal>
    </ConfigProvider>
  )
}
