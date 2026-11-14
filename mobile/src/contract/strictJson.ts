// JSON 里的重复键（Judge C5 的 G-1、主控 C6 第 4 条）。
//
// JSON.parse 遇到同一个对象里的重复键时取后一个，前一个不报错、悄悄丢掉。所以"前一份带金额、后一份干净"能过白名单，
// 而原文原样落地时还带着前一份。后端用 Python 的 json.dumps 生成，产生不了重复键；出现了就说明内容被改过。
// 这里在 JSON.parse 之前把原文扫一遍：任何一层的任何一个对象里有重复的键，返回那个键的路径；没有返回 null。
// 键按 JSON 解码之后的值比（"a" 和 "a" 算同一个）。不合法的 JSON 交给 JSON.parse 去报错，这里返回 null。

export function findDuplicateKey(text: string): string | null {
  let i = 0
  const n = text.length
  const ws = () => {
    while (i < n && (text[i] === ' ' || text[i] === '\n' || text[i] === '\r' || text[i] === '\t')) i++
  }
  const str = (): string | null => {
    // 当前位置是 "
    const start = i
    i++
    while (i < n) {
      const c = text[i]
      if (c === '\\') i += 2
      else if (c === '"') {
        i++
        try {
          return JSON.parse(text.slice(start, i)) as string
        } catch {
          return null
        }
      } else i++
    }
    return null
  }
  // 返回重复键的路径；没有返回 null；格式不对时返回 undefined（交给 JSON.parse 报错）
  const value = (path: string): string | null | undefined => {
    ws()
    const c = text[i]
    if (c === '{') {
      i++
      const seen = new Set<string>()
      ws()
      if (text[i] === '}') {
        i++
        return null
      }
      for (;;) {
        ws()
        if (text[i] !== '"') return undefined
        const k = str()
        if (k === null) return undefined
        if (seen.has(k)) return `${path}.${k}`
        seen.add(k)
        ws()
        if (text[i] !== ':') return undefined
        i++
        const r = value(`${path}.${k}`)
        if (r !== null) return r
        ws()
        if (text[i] === ',') {
          i++
          continue
        }
        if (text[i] === '}') {
          i++
          return null
        }
        return undefined
      }
    }
    if (c === '[') {
      i++
      ws()
      if (text[i] === ']') {
        i++
        return null
      }
      for (let k = 0; ; k++) {
        const r = value(`${path}[${k}]`)
        if (r !== null) return r
        ws()
        if (text[i] === ',') {
          i++
          continue
        }
        if (text[i] === ']') {
          i++
          return null
        }
        return undefined
      }
    }
    if (c === '"') return str() === null ? undefined : null
    // 数字、true、false、null：跳到下一个分隔符
    while (i < n && !',]}'.includes(text[i]) && !' \n\r\t'.includes(text[i])) i++
    return null
  }
  const r = value('$')
  return r === undefined ? null : r
}

/**
 * 原文在 JSON.parse 之前的结构检查：有重复键，或者嵌套深到扫描本身出错（Judge C5 复核的 F-3：十万层的数组让递归溢出），
 * 都返回一句原因；没问题返回 null。调用方据此整份拒收。这里自己接住所有异常，不往外抛。
 */
export function jsonShapeProblem(text: string): string | null {
  try {
    const dup = findDuplicateKey(text)
    return dup === null ? null : `有重复的键（${dup}）`
  } catch {
    return '结构不对（嵌套太深，或者读不了）'
  }
}
