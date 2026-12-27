import {defineConfig} from '@playwright/test'
import config from '../playwright.config'

if(process.env.CLOSURE_PUBLIC_RUN!=='deepseek-5'||!process.env.CLOSURE_EVIDENCE)
  throw Error('Use the opt-in isolated runner. This test can incur real charges.')

export default defineConfig({...config,testDir:'.',testMatch:'m4.paid.ts',retries:0,timeout:360_000,
  outputDir:process.env.CLOSURE_EVIDENCE+'/local-playwright'})
