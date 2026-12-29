import {defineConfig} from '@playwright/test'
import config from '../playwright.config'
if(!['m6-offline','m6-guarded'].includes(process.env.CLOSURE_PUBLIC_RUN??'')||!process.env.CLOSURE_EVIDENCE)
  throw Error('Requires the private M6 runner')
export default defineConfig({...config,testDir:'.',testMatch:'portfolio.paid.ts',retries:0,timeout:540000,
  outputDir:process.env.CLOSURE_EVIDENCE+'/local-playwright'})
