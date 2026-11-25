import type { Amount, AssetType } from '../api/types'
import React, { useState, useRef } from 'react'
import { AutoComplete, Spin } from 'antd'
import { watchApi, marketApi } from '../api/client'

/**
 * 智能证券/基金代码与简称联想搜索输入框
 * 兼容 Ant Design Form.Item 受控 value / onChange，同时在选中或失焦时回调完整标的信息
 */
interface AssetOption {
  value: string
  rawName: string
  label: React.ReactNode
}

interface AssetAutoCompleteProps {
  value?: string
  onChange?: (value: string) => void
  assetType?: AssetType
  disabled?: boolean
  placeholder?: string
  onSelectAsset?: (asset: { code: string; name: string; price?: Amount }) => void
}

export default function AssetAutoComplete({
  value,
  onChange,
  assetType = 'stock',
  disabled = false,
  placeholder,
  onSelectAsset,
}: AssetAutoCompleteProps) {
  const [options, setOptions] = useState<AssetOption[]>([])
  const [fetching, setFetching] = useState(false)
  const timerRef = useRef<ReturnType<typeof setTimeout> | null>(null)

  const triggerSearch = (kw: string) => {
    if (timerRef.current) clearTimeout(timerRef.current)
    const q = (kw || '').trim()
    if (!q) {
      setOptions([])
      return
    }
    timerRef.current = setTimeout(async () => {
      setFetching(true)
      try {
        const res = await watchApi.search(q, assetType)
        const list = res.data || []
        setOptions(
          list.map((item) => ({
            value: item.code,
            rawName: item.name,
            label: (
              <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 8 }}>
                <span style={{ fontWeight: 500, overflow: 'hidden', textOverflow: 'ellipsis' }}>
                  {item.name}
                </span>
                <span className="code-chip">{item.code}</span>
              </div>
            ),
          }))
        )
      } catch {
        setOptions([])
      } finally {
        setFetching(false)
      }
    }, 240)
  }

  const enrichQuote = async (code: string, fallbackName = '') => {
    if (!code || !onSelectAsset) return
    try {
      const res = assetType === 'fund' ? await marketApi.fund(code) : await marketApi.stock(code)
      const info = res.data || {}
      const price = assetType === 'fund' ? info.est_nav || info.nav : info.price
      onSelectAsset({
        code: info.code || code,
        name: info.name || fallbackName,
        price,
      })
    } catch {
      if (fallbackName) {
        onSelectAsset({ code, name: fallbackName, price: undefined })
      }
    }
  }

  return (
    <AutoComplete<string, AssetOption>
      value={value}
      disabled={disabled}
      options={options}
      onSearch={triggerSearch}
      onChange={(val) => onChange?.(val)}
      onSelect={(val, option) => {
        onChange?.(val)
        enrichQuote(val, option?.rawName)
      }}
      onBlur={() => {
        const cur = (value || '').trim()
        if (cur.length >= 6) {
          enrichQuote(cur)
        }
      }}
      placeholder={
        placeholder ||
        (assetType === 'fund' ? '输入基金简称或代码，如 沪深300 / 000001' : '输入简称、拼音或代码，如 招行 / 600036')
      }
      notFoundContent={fetching ? <Spin size="small" /> : null}
      style={{ width: '100%' }}
    />
  )
}
