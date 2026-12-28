import {defineConfig} from '@playwright/test'
import config from '../playwright.config'

if(!['team-guarded','team-offline'].includes(process.env.CLOSURE_PUBLIC_RUN??'')||!process.env.CLOSURE_EVIDENCE)
  throw Error('Requires an isolated, budget-guarded workbench')

export default defineConfig({...config,testDir:'.',testMatch:'team.paid.ts',retries:0,timeout:540000,
  use:{...config.use,video:{mode:'on',size:{width:1440,height:960}}},
  outputDir:process.env.CLOSURE_EVIDENCE+'/local-playwright'})
