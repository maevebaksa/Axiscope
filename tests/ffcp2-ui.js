// Simulate an entire page session without sending commands to a printer.
const vm = require('node:vm')
const assert = require('node:assert/strict')
const fs = require('node:fs')
const html = fs.readFileSync(__dirname+'/../axiscope-idex.html','utf8')
const script = html.split('<script>')[1].split('</script>')[0]
class Element {
    constructor(){this.children=[];this.style={};this.dataset={}}
    append(el){this.children.push(el)}
    add(el){this.append(el)}
    replaceChildren(...els){this.children=els}
}
const elements = Object.fromEntries([...html.matchAll(/ id="(.*?)"/g)].map(m=>[m[1],new Element()]))
const tools = [0,1].map(tool=>({dataset:{tool:String(tool)}}))
const document = {
    getElementById:id=>elements[id], createElement:()=>new Element(),
    querySelectorAll:s=>s==='[data-tool]'?tools:s==='#steps button'?elements.steps.children:[]
}
const a = {phase:'idle',tool:0,clearance:null,test:0,pressed:null,camera:[],contacts:[],result:null,max_travel:.8,current:[0,0,0]}
const state = {axiscope_idex:a,toolhead:{position:[100,80,60]}}
const commands = []
const mock = async(path,opt)=>{
    if(path==='/printer/gcode/script'){
        const cmd=JSON.parse(opt.body).script
        commands.push(cmd)
        if(cmd.includes('BEGIN'))Object.assign(a,{phase:'test',clearance:a.stations?.safe_z||60,automatic:cmd.includes('AUTO=1')})
        if(cmd.includes('ACTION=CAMERA')){a.phase='xy0';state.toolhead.position[2]=38}
        if(cmd.includes('ALIGN T=0')){a.tool=1;a.phase='xy1'}
        if(cmd.includes('ALIGN T=1')){a.tool=0;a.phase='idle';a.automatic=false;state.toolhead.position[2]=60}
        if(cmd==='CXC_STATUS' && ++a.test===3)a.phase=a.automatic?'ready':'xy0'
        if(cmd.includes('SELECT'))a.tool=Number(cmd.slice(-1))
        if(cmd.includes('CAPTURE')){a.phase='z'+a.tool;a.camera.push([100,80,38])}
        if(cmd.includes('PROBE')){
            a.phase=a.tool?'review':'xy1'
            a.contacts.push([120,80,40])
            if(a.tool)a.result=[.1,-.1,.15]
        }
    }
    return {ok:true,json:async()=>({result:{status:state}})}
}
const ctx = {document,localStorage:{getItem:()=>'',setItem:()=>{}},Option:Element,
    fetch:mock,confirm:()=>true,setInterval:()=>{}}
vm.runInNewContext(script,ctx)
async function run(){
    await new Promise(resolve=>setImmediate(resolve))
    const click=async el=>{assert.equal(el.disabled,false);await el.onclick();assert.equal(elements.alert.textContent,'')}
    for(let i=0;i<6;i++)await click(elements.next)
    assert.equal(elements.next.disabled,true)
    await click(tools[1])
    await click(elements.next)
    await click(elements.next)
    assert.equal(elements.next.disabled,true)
    await click(tools[0])
    await click(elements.next)
    assert.deepEqual(commands,[
        'AXISCOPE_IDEX ACTION=BEGIN CLEAR=1','CXC_STATUS','CXC_STATUS','CXC_STATUS',
        'AXISCOPE_IDEX ACTION=CAPTURE','AXISCOPE_IDEX ACTION=PROBE T=0 CENTERED=1',
        'AXISCOPE_IDEX ACTION=SELECT T=1','AXISCOPE_IDEX ACTION=CAPTURE',
        'AXISCOPE_IDEX ACTION=PROBE T=1 CENTERED=1','AXISCOPE_IDEX ACTION=SELECT T=0',
        'AXISCOPE_IDEX ACTION=SAVE CONFIRM=1'])
    Object.assign(a,{phase:'idle',test:0,stations:{safe_z:38,camera:[100,80,38],switch:[120,80,40],auto_save:true}})
    vm.runInNewContext('render()',ctx)
    a.clearance=38
    commands.length=0
    for(let i=0;i<6;i++)await click(elements.next)
    assert.equal(tools[0].disabled,true)
    assert.equal(elements.steps.children[2].disabled,true)
    ctx.confirm=()=>false
    await click(elements.next)
    assert.equal(commands.length,6)
    ctx.confirm=()=>true
    await click(elements.next)
    assert.deepEqual(commands,[
        'AXISCOPE_IDEX ACTION=BEGIN CLEAR=1 AUTO=1','CXC_STATUS','CXC_STATUS','CXC_STATUS',
        'AXISCOPE_IDEX ACTION=CAMERA','AXISCOPE_IDEX ACTION=ALIGN T=0','AXISCOPE_IDEX ACTION=ALIGN T=1'])
    console.log('FFCP2 manual and automatic UI sessions passed')
}
run().catch(e=>{console.error(e);process.exitCode=1})
