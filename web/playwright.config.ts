import { defineConfig } from '@playwright/test'
import { existsSync } from 'node:fs'

const origin = process.env.CLOSURE_ORIGIN || 'http://127.0.0.1:8640'
if (!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin)) throw Error('Only a loopback test origin is supported')

export default defineConfig({
  testDir:'./tests', testMatch:'**/*.spec.ts', workers:1, timeout:180000, forbidOnly:true,
  reporter:'list', expect:{timeout:10000},
  use:{
    baseURL:origin, actionTimeout:12000, viewport:{width:1440,height:960},
    channel:process.env.CLOSURE_CHROME_CHANNEL || (existsSync('/Applications/Google Chrome.app')?'chrome':undefined),
    trace:'off', screenshot:'off', video:'off',
  },
})
