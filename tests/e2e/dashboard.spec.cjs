const {test,expect}=require('@playwright/test');
const {randomUUID}=require('node:crypto');

test('local operator workflow',async ({page,request,baseURL})=>{
  const errors=[];
  page.on('pageerror',e=>errors.push(e.message));
  await page.route('**/*',route=>new URL(route.request().url()).origin===baseURL?route.continue():route.abort());
  async function send(path,data={},method='POST'){
    const res=await request.fetch('/api/v1/'+path,{method,headers:{Origin:baseURL,'X-Hub-Token':'synthetic-local'},
      data:{schema_version:1,...data}});
    expect(res.ok(),path+' '+res.status()).toBeTruthy();
    return res.json();
  }
  const session=await send('streams:attach',{tab_id:7,post_url:'https://www.facebook.com/synthetic/videos/42/',
    selector_profile:'fake',extension_version:'test'});
  const heartbeat=()=>send('streams/'+session.stream_id+'/heartbeat',{session_id:session.session_id,visible_comment_nodes:4});
  const event=(author_name,text,dm_state='available')=>send('events/comments',{...session,post_id:'42',
    client_event_id:randomUUID(),capture_mode:'live',author_key:'synthetic',author_name,text,dm_state,
    has_attachment:false,selector_profile:'fake'});
  const settings=values=>send('settings',{settings:values},'PUT');
  await page.goto('/');
  await page.getByLabel('Hub token').fill('synthetic-local');
  await page.getByText('Open dashboard',{exact:false}).click();
  await expect(page.getByText('Connected',{exact:true})).toBeVisible();
  const row=name=>page.getByRole('article').filter({hasText:name});
  const reason=async(name,why)=>{
    const b=row(name).getByRole('button',{name:'DM',exact:true});
    await expect(b).toBeDisabled();
    await expect(b).toHaveAttribute('title',why);
  };
  const first=await event('Buyer One','Blue shirt');
  await reason('Buyer One','Extension offline');
  await heartbeat();
  const dm=row('Buyer One').getByRole('button',{name:'DM',exact:true});
  await expect(dm).toBeEnabled();
  await row('Buyer One').hover();
  await event('Buyer Two','Khmer · ខ្មែរ','none');
  await expect(page.getByText('↑ 1 new')).toBeVisible();
  await expect(row('Buyer Two')).toHaveCount(0);
  await page.getByText('↑ 1 new').click();
  await page.mouse.move(0,0);
  await reason('Buyer Two','No message button');
  await event('Buyer Three','中文 · order 3','replied');
  await reason('Buyer Three','Already replied');
  const gone=await event('Buyer Four','Archived item');
  await send('events/comments:update',{...session,post_id:'42',comment_id:gone.id,deleted:true});
  await reason('Buyer Four','Node not on page');
  await settings({dm_daily_cap:0});
  await reason('Buyer One','Daily cap reached');
  await settings({dm_daily_cap:200});
  await page.getByText('Pause all').click();
  await reason('Buyer One','Paused');
  await page.getByText('Resume',{exact:true}).click();
  await expect(dm).toBeEnabled();
  await dm.click();
  await expect(page.getByText(/Starts in [1-5]s/)).toBeVisible();
  await expect(page.getByText(/Hi Buyer One/)).toBeVisible();
  await page.getByRole('button',{name:'Cancel',exact:true}).click();
  await expect(page.getByText('Queue is empty')).toBeVisible();
  await expect(page.getByText('DM · cancelled',{exact:true})).toBeVisible();
  await page.getByRole('searchbox').fill('shirt');
  await expect(page.getByRole('article')).toHaveCount(1);
  await expect(row('Buyer One')).toBeVisible();
  await page.getByRole('searchbox').fill('');
  await expect(page.getByRole('article')).toHaveCount(4);
  await page.getByText('Settings',{exact:true}).click();
  await page.getByText('Test sheet').click();
  await expect(page.getByRole('img',{name:'Multilingual thermal test sheet'})).toHaveAttribute('width','384');
  await page.getByLabel('DM template').fill('Thanks {author_name}');
  await expect(page.getByText('Thanks Alex Chen')).toBeVisible();
  await page.getByLabel('Cancel window (seconds)').fill('1');
  await page.getByText('Save settings').click();
  await heartbeat();
  await dm.click();
  await expect(page.getByText('Waiting for worker')).toBeVisible();
  await expect.poll(async()=>appClaim(),{timeout:3500}).toBe(200);
  async function appClaim(){
    const res=await request.post('/api/v1/dm/claim',{headers:{Origin:baseURL,'X-Hub-Token':'synthetic-local'},
      data:{...session,worker_id:'fake'}});
    if(res.status()===200){
      const claim=await res.json();
      expect(claim.comment_id).toBe(first.id);
      const path='actions/'+claim.action_id+'/';
      await send(path+'checkpoint',{...session,lease_token:claim.lease_token,stage:'about_to_send'});
      await send(path+'ack',{lease_token:claim.lease_token,outcome:'sent_unconfirmed'});
    }
    return res.status();
  }
  await page.getByText('Review DM').click();
  await page.getByText('Mark sent',{exact:true}).click();
  await reason('Buyer One','Already replied');
  await page.getByRole('button',{name:/Alerts/}).click();
  await expect(page.getByText(/Acknowledged/)).toBeVisible();
  await page.getByLabel('Close',{exact:true}).click();
  await page.setViewportSize({width:390,height:844});
  await row('Buyer Two').getByRole('button',{name:'Print',exact:true}).click();
  await row('Buyer Two').getByText('Preview ×1').click();
  await expect(page.getByRole('img',{name:'Receipt'})).toHaveAttribute('width','384');
  await page.getByLabel('Close',{exact:true}).click();
  expect(await page.evaluate(()=>document.documentElement.scrollWidth<=window.innerWidth)).toBe(true);
  expect(errors).toEqual([]);
});
