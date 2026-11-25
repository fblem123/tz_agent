import { useState } from 'react'
import { Alert, Button, Input, Modal, Space, Typography } from 'antd'
import { apiErrorMessage, createMcpToken } from '../api/client'

export default function McpAccess() {
  const [open, setOpen] = useState(false)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState('')
  const [access, setAccess] = useState<{ token: string; expires_at: number } | null>(null)

  async function generate() {
    setLoading(true)
    setError('')
    try {
      const { data } = await createMcpToken()
      setAccess(data)
    } catch (failure) {
      setError(apiErrorMessage(failure, '生成 MCP 令牌失败。'))
    } finally {
      setLoading(false)
    }
  }

  return <>
    <Button onClick={() => setOpen(true)}>MCP 访问</Button>
    <Modal title="MCP 只读访问" open={open} footer={null} closable={!loading} maskClosable={!loading} keyboard={!loading}
      onCancel={() => { setOpen(false); setAccess(null); setError('') }}>
      <Space direction="vertical" style={{ width: '100%' }}>
        <Typography.Text>将令牌设为受信 MCP 客户端的 TZAGENT_MCP_TOKEN。令牌仅能查询当前工作台，有效期一小时。</Typography.Text>
        <Button type="primary" onClick={() => void generate()} loading={loading}>生成令牌</Button>
        {error && <Alert type="error" showIcon message={error} />}
        {access && <>
          <Input aria-label="MCP 令牌" readOnly value={access.token} onFocus={(event) => event.target.select()} />
          <Typography.Text type="secondary">有效至 {new Date(access.expires_at * 1000).toLocaleString('zh-CN')}</Typography.Text>
        </>}
      </Space>
    </Modal>
  </>
}
