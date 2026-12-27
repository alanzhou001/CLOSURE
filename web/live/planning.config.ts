import {defineConfig} from '@playwright/test'
import config from '../playwright.config'

if(!['planning-deepseek-8','planning-offline'].includes(process.env.CLOSURE_PUBLIC_RUN??'')||!process.env.CLOSURE_EVIDENCE)
  throw Error('Run scripts/m4_planning_live.py with a disposable instance first.')

export default defineConfig({...config,testDir:'.',testMatch:'planning.paid.ts',retries:0,timeout:540_000,
  use:{...config.use,video:{mode:'on',size:{width:1440,height:960}}},
  outputDir:process.env.CLOSURE_EVIDENCE+'/local-playwright'})
