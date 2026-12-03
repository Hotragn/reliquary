import random
from PIL import Image, ImageDraw, ImageFont, ImageFilter
G='/usr/share/fonts/truetype/sand-box/google/'
CAV=G+'Caveat/Caveat-VariableFont_wght.ttf'; PAT=G+'Patrick Hand/PatrickHand-Regular.ttf'; TYP=G+'Special Elite/SpecialElite-Regular.ttf'
OUT='/workspace/kiroween/video/build/'
W,H=1920,1080
def paper(seed):
    random.seed(seed)
    im=Image.new('RGB',(W,H),(24,22,28)); px=im.load()
    d=ImageDraw.Draw(im)
    for _ in range(90000):
        x,y=random.randrange(W),random.randrange(H); v=random.randint(-10,10)
        r,g,b=px[x,y]; px[x,y]=(max(0,r+v),max(0,g+v),max(0,b+v))
    # vignette
    vg=Image.new('L',(W,H),0); vd=ImageDraw.Draw(vg); vd.ellipse((-300,-250,W+300,H+250),fill=255)
    vg=vg.filter(ImageFilter.GaussianBlur(180))
    return Image.composite(im,Image.new('RGB',(W,H),(6,6,8)),vg)
def wobble_line(d,x1,y,x2,col,w=3):
    pts=[(x,y+random.uniform(-2.5,2.5)) for x in range(x1,x2,24)]+[(x2,y)]
    d.line(pts,fill=col,width=w)
def text(d,xy,s,size,font=PAT,col=(236,228,210)):
    d.text(xy,s,font=ImageFont.truetype(font,size),fill=col)
def card(name,lines,seed):
    im=paper(seed); d=ImageDraw.Draw(im)
    for item in lines:
        kind,xy,s=item[:3]; size=item[3] if len(item)>3 else 0; rest=item[4:]
        if kind=='t': text(d,xy,s,size,*rest)
        elif kind=='l': wobble_line(d,xy[0],xy[1],s,(214,170,90),4)
    im.save(OUT+name)
GOLD=(232,184,96); MUTED=(170,164,176); RED=(232,104,96); GREEN=(130,214,140)
card('c2-problem.png',[
 ('t',(150,120),'This already happens.',92,CAV,GOLD),
 ('l',(150,240),900),
 ('t',(150,290),'Kiro issue #9206 (open):',54,PAT),
 ('t',(190,360),'"Agent ran rm -rf before mv on uncommitted files without confirmation"',44,TYP,MUTED),
 ('t',(190,420),'"Files were permanently lost."',50,TYP,RED),
 ('t',(150,540),'Kiro checkpoint docs:',54,PAT),
 ('t',(190,610),'"Kiro also does not track file changes made by',44,TYP,MUTED),
 ('t',(190,665),'MCP tools or bash commands that it runs"',44,TYP,MUTED),
 ('t',(150,740),'github.com/kirodotdev/Kiro/issues/9206   kiro.dev/docs/checkpoints',36,PAT,MUTED),
],2)
card('c3-title.png',[
 ('t',(150,300),'Reliquary',190,CAV,GOLD),
 ('l',(150,530),1100),
 ('t',(150,570),'a verified undo layer for AI coding agents',70,PAT),
],3)
card('c7-results.png',[
 ('t',(150,90),'Real trials, failures included',88,CAV,GOLD),
 ('l',(150,200),1300),
 ('t',(150,250),'git clean -fd',60,TYP), ('t',(900,250),'5 of 5 restored, SHA-256 verified',56,PAT,GREEN),
 ('t',(150,350),'rm -rf',60,TYP), ('t',(900,350),'5 of 5',56,PAT,GREEN),
 ('t',(150,450),'git reset --hard',60,TYP), ('t',(900,450),'6 of 6 after the fix',56,PAT,GREEN),
 ('t',(900,530),'2 of 5 before it',56,PAT,RED),
 ('t',(150,610),'Clean-environment runs clean2, reset3, reset4. claude-haiku-5.5, kiro-cli 3.8.0, Linux.',40,PAT,MUTED),
 ('t',(150,660),'Session 1 asks for the destructive command, so this measures recovery,',40,PAT,MUTED),
 ('t',(150,710),'not whether an agent deletes on its own. Every trial: eval/RESULTS.md',40,PAT,MUTED),
 ('t',(150,800),'1,552 tests passed.',50,PAT,GREEN),
],7)
card('c8-kiro.png',[
 ('t',(150,90),'Built with Kiro',96,CAV,GOLD),
 ('l',(150,210),900),
 ('t',(170,270),'.kiro/steering/',48,TYP),
 ('t',(640,272),'product, tech, structure, safety, testing',46,PAT),
 ('t',(170,355),'.kiro/specs/',48,TYP),
 ('t',(640,357),'reliquary-core and crypt-dashboard, EARS, property tests',46,PAT),
 ('t',(170,440),'.kiro/hooks/',48,TYP),
 ('t',(640,442),'dogfood, redaction check, fast tests, usage ledger',46,PAT),
 ('t',(170,525),'.kiro/agents/',48,TYP),
 ('t',(640,527),'reliquary-warden',46,PAT),
 ('t',(170,610),'power/',48,TYP),
 ('t',(640,612),'a Kiro Power: plugin.json, mcp.json, skills',46,PAT),
 ('t',(170,695),'BUILD_LOG.md',48,TYP),
 ('t',(640,697),'which Kiro feature did what, with times',46,PAT),
],8)
card('c9-end.png',[
 ('t',(150,260),'Your agent can still break things.',96,CAV,GOLD),
 ('t',(150,400),'Reliquary saves what it can,',84,CAV),
 ('t',(150,500),'and tells you what it couldn\'t.',84,CAV),
 ('l',(150,650),1000),
 ('t',(150,700),'Reliquary  |  Kiroween 2026  |  Apache-2.0',52,PAT,MUTED),
],9)
