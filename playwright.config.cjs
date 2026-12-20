const {defineConfig}=require('@playwright/test');
const baseURL='http://127.0.0.1:18764';
const python=process.platform==='win32'?require('node:path').join('.venv','Scripts','python.exe'):'.venv/bin/python';
module.exports=defineConfig({
  workers:1,timeout:45000,
  use:{actionTimeout:4500,baseURL,viewport:{width:1360,height:880},launchOptions:{
    executablePath:process.env.HUB_TEST_CHROMIUM,
    args:['--disable-background-networking','--disable-component-update']
  }},
  webServer:{command:python+' -m uvicorn hub:app --app-dir tests/e2e --host 127.0.0.1 --port 18764 --no-access-log',
    url:baseURL,reuseExistingServer:false,timeout:30000}
});


