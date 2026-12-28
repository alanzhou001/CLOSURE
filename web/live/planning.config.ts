import {defineConfig} from '@playwright/test'
import config from '../playwright.config'

const mode=process.env.CLOSURE_PUBLIC_RUN??''
if(!['planning-deepseek-8','planning-offline','conversation-deepseek-7','conversation-offline'].includes(mode)||!process.env.CLOSURE_EVIDENCE)
  throw Error('Run the opt-in planning or conversation driver with a disposable instance first.')

export default defineConfig({...config,testDir:'.',testMatch:mode.startsWith('conversation-')?'conversation.paid.ts':'planning.paid.ts',retries:0,timeout:540_000,
  use:{...config.use,video:{mode:'on',size:{width:1440,height:960}}},
  outputDir:process.env.CLOSURE_EVIDENCE+'/local-playwright'})
