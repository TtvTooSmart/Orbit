'use strict'
// Keep the complete reply in the conversation. Only the DOM sees a prefix.
// A delta can be a fraction of a token or a whole paragraph, so meter visible
// text independently and use the final token count when the engine supplies it.
window.ReplyReader=class ReplyReader {
 constructor(paint){
  this.paint=paint
  this.parts=new Intl.Segmenter(undefined,{granularity:'grapheme'})
  this.reset()
 }
 reset(){
  if(this.timer!=null)cancelAnimationFrame(this.timer)
  this.timer=null
  this.item=null
  this.end=0
  this.done=this.skip=false
  this.next=0
 }
 get pending(){return !!this.item&&!this.skip&&this.end<this.item.content.length}
 get waiting(){return this.pending&&(this.done||this.item.content.length-this.end>=18)}
 text(item){return this.item===item&&this.pending?item.content.slice(0,this.end):item.content}
 feed(item,setting,done=false){
  if(this.item!==item){
   this.reset()
   this.item=item
   this.rate=[0,15,18,20].includes(setting)?setting:18
   this.skip=!this.rate
  }
  this.done=done
  if(this.skip||!this.pending){
   if(done)this.reset()
   return
  }
  if(this.timer==null)this.tick(performance.now())
 }
 step(){
  const s=this.item.content
  // Work in bounded chunks. Never split a surrogate pair, a combined emoji
  // or a character with an accent when revealing the next group.
  const sample=s.slice(this.end,this.end+128)
  let cost=0,length=0
  for(const {segment} of this.parts.segment(sample)){
   const weight=segment.charCodeAt(0)<128 ? .25 : 1
   if(cost&&cost+weight>1)break
   cost+=weight
   length+=segment.length
   if(cost>=1)break
  }
  this.end+=length
  const n=this.item.tokens
  if(this.done&&Number.isFinite(n)&&n>0){
   // Counts can include hidden thinking. Bound their impact.
   cost=Math.max(cost*.5,Math.min(cost*2,length*n/s.length))
  }
  return cost
 }
 tick(now){
  this.timer=null
  if(!this.pending)return
  if(now>=this.next){
   const item=this.item
   // Avoid large catch-up jumps on resume or after a stalled engine.
   const interval=1000/this.rate
   this.next=Math.max(this.next,now-interval*.4)
   do{this.next+=this.step()*interval}while(this.pending&&this.next<=now)
   if(this.done&&!this.pending)this.reset()
   this.paint(item)
  }
  if(this.pending)this.timer=requestAnimationFrame(t=>this.tick(t))
 }
 reveal(){
  if(!this.item)return
  const item=this.item
  if(this.done)this.reset()
  else{
   this.skip=true
   if(this.timer!=null)cancelAnimationFrame(this.timer)
   this.timer=null
  }
  this.paint(item)
 }
}
