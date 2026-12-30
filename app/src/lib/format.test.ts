import { describe, expect, it } from 'vitest'
import { clock, duration, spanWords } from './format'
import { setLang } from './i18n'

describe('turn time', () => {
  it('carries rounded minutes into hours', () => {
    setLang('tr')
    expect(duration(7199)).toBe('2 sa 0 dk')
  })
  it('ticks as m:ss / h:mm:ss', () => {
    expect(clock(313)).toBe('5:13')
    expect(clock(7)).toBe('0:07')
    expect(clock(3729)).toBe('1:02:09')
  })
  it('says a finished turn in words', () => {
    setLang('tr')
    expect(spanWords(3900)).toBe('1 saat 5 dakika')
    expect(spanWords(3600)).toBe('1 saat')
    expect(spanWords(313)).toBe('5 dakika')
    expect(spanWords(40)).toBe('40 saniye')
  })
})
