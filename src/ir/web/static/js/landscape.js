/* A small original print of the riverfront, drawn locally at display resolution. */
(function(){
  "use strict";
  const panel=document.getElementById("landscape");
  const canvas=document.createElement("canvas");
  canvas.width=1960;canvas.height=720;
  const c=canvas.getContext("2d");
  c.scale(2,2);
  let seed=181;
  function random(){seed=seed*16807%2147483647;return seed/2147483647;}
  function fill(color,x,y,w,h){c.fillStyle=color;c.fillRect(x,y,w,h);}
  function path(d,color,stroke,width){
    const p=new Path2D(d);
    if(color){c.fillStyle=color;c.fill(p);}
    if(stroke){c.strokeStyle=stroke;c.lineWidth=width||1;c.stroke(p);}
  }
  function line(x,y,u,v,col,w){
    c.beginPath();c.moveTo(x,y);c.lineTo(u,v);c.lineWidth=w||1;c.strokeStyle=col;c.stroke();
  }
  function circle(x,y,r,col){c.beginPath();c.arc(x,y,r,0,Math.PI*2);c.fillStyle=col;c.fill();}
  const blue="#264858",mid="#55727b",paper="#f6f3ea",pale="#b9c9c5",water=268;
  function ridge(points,base,ink,opacity){
    let poly="M"+points[0][0]+" "+base+" ";
    let shade="";
    for(let k=1;k<points.length;k++){
      const [x1,y1]=points[k-1], [x2,y2]=points[k];
      let offset=0;
      for(let x=x1;x<x2;x+=2.4){
        const t=(x-x1)/(x2-x1);
        offset=.78*offset+(random()-.5)*6;
        const y=y1*(1-t)+y2*t+offset*Math.sin(t*Math.PI);
        poly+="L"+x+" "+y;
        if(random()>.3) shade+="M"+x+" "+y+"l-12 "+(12+random()*18);
      }
    }
    c.save();c.globalAlpha=opacity;
    const grad=c.createLinearGradient(0,95,0,base);
    grad.addColorStop(0,ink);grad.addColorStop(.64,ink);grad.addColorStop(1,paper);
    path(poly+"L980 "+base+"Z",grad);
    c.clip(new Path2D(poly+"L980 "+base+"Z"));
    path(shade,null,"#f9f9ef55",.55);c.restore();
  }
  const sun=c.createLinearGradient(0,43,0,183);
  sun.addColorStop(0,"#d35138");sun.addColorStop(.85,"#ec8861");sun.addColorStop(1,"#efaa7c");
  circle(594,122,72,sun);
  for(let i=0;i<50;i++){
    const x=random()*900+100,y=40+random()*165;
    fill("#fbf9ef92",x,y,random()*135,random()*1.5+.3);
  }
  ridge([[0,205],[195,169],[228,176],[276,160],[294,164],[392,106],[421,129],[433,125],[499,165],[543,143],[582,169],[638,145],[700,155],[819,101],[871,116],[936,91],[980,77]],241,"#b9cbc8",.82);
  ridge([[0,227],[120,180],[260,205],[348,155],[380,171],[408,153],[422,158],[460,136],[490,149],[510,144],[563,183],[591,174],[663,204],[747,139],[792,150],[820,124],[889,154],[980,94]],236,"#8faea9",.7);
  ridge([[0,230],[265,168],[326,195],[373,178],[397,180],[447,161],[470,177],[495,172],[529,187],[590,203],[644,165],[710,169],[841,123],[890,136],[951,120],[980,145]],256,"#79959a",.62);
  const haze=c.createLinearGradient(0,160,0,244);
  haze.addColorStop(0,"#f4f3e900");haze.addColorStop(1,"#f7f4eaea");
  fill(haze,0,161,980,106);
  function block(x,b,w,h,a,bg,detail){
    const y=b-h;
    fill(a,x,y,w,h);
    fill(bg,x+w*.67,y,w*.33,h);
    if(random()>.46)fill(a,x+2,y-3,w*.52,3);
    if(random()>.8)fill(a,x+w*.35,y-10,1,10);
    if(detail){
      if(random()>.42){
        for(let q=y+2;q<b;q+=3.4)fill("#f5f1e857",x+.5,q,w-1,.65);
      }else{
        for(let q=x+1.7;q<x+w-1;q+=3)fill("#f5f1e868",q,y+1,.68,h-2);
      }
    }
  }
  for(let row=0;row<3;row++){
    for(let x=170;x<980;){
      const height=(14+random()*random()*(x<490?44:84))*(row===0?1:.73);
      const color=["#b2c2bf","#8ba3a3","#789393"][row];
      const w=4+random()*(10+row*3);
      block(x,water-25+row*9,w,height,color,["#a5b7b7","#718e93","#58747d"][row],row>0);
      x+=w+random()*6;
    }
  }
  // Riverside towers. Deliberate gaps leave the sun and the mountain ridge visible.
  function tower(x,w,height,left,right){
    const y=water-height;
    block(x,water-8,w,height-8,left,right,true);
    for(let i=3;i<w*.7;i+=4)fill("#eff1e68a",x+i,y,1,height-9);
    fill("#f3f2e790",x,y,w,1.5);
  }
  tower(514,18,75,"#7a969b","#4a6b76");
  tower(538,25,87,"#637f87","#365866");
  tower(638,26,113,"#557681","#274c5b");
  tower(678,24,139,"#63838b","#45636f");
  tower(705,20,106,"#91aaa9","#627f87");
  tower(904,35,178,"#6c8b92","#4a6873");
  tower(946,30,137,"#82989c","#3f6470");
  // A tapering tower with an open, trussed crown.
  path("M819 258L828 96L867 84L880 258Z",mid);
  path("M845 256L858 88L867 84L880 258Z",blue);
  path("M831 100L862 91L854 119H836Z","#e8ebe1");
  for(let y=123;y<258;y+=3.6)line(828-(y-96)*.05,y,867+(y-84)*.075,y-3,"#ceddd9a6",.76);
  path("M827 98L836 119L856 256M866 87L854 119L826 258",null,"#e7ebe19a",1.15);
  // Twisting, glazed high-rise.
  path("M766 259Q765 203 784 139Q796 94 786 44Q802 36 817 47Q829 141 812 208L823 259Z","#547683");
  path("M766 251Q801 170 792 116L786 44Q804 37 812 43Q824 114 790 196L782 255Z","#a4bab6");
  path("M817 47Q812 163 787 220L789 260H823L815 210Q830 111 817 47Z","#294e60");
  for(let y=49;y<244;y+=3.25){
    const p=(y-49)/195;
    line(787-21*p+Math.sin(p*5)*6,y,817+Math.sin(p*4)*6,y-1-p*4,"#dbe3dba1",.65);
  }
  path("M786 44Q802 36 817 47M781 234Q821 134 809 43",null,"#e1e7dd",1.4);
  // Stepped office tower.
  for(let j=0;j<8;j++) {
    const x=722+j*2.2,y=190-j*(18-j);
    block(x,256,46-j*4.4,256-y,j%2?"#3b606f":"#557784",blue,true);
  }
  fill(blue,743,75,2,42);
  // Observation tower.
  path("M568 262L599 170L603 175L583 262ZM630 262L603 170L599 175L617 262Z",blue);
  fill(blue,595,113,10,132);
  fill("#b9c9c4",598,113,2,130);
  line(600,48,600,119,blue,1.55);
  fill(blue,597.5,81,5,39);fill(blue,596,94,8,3);fill(blue,596,75,8,2);
  for(const [y,r] of [[86,6.5],[119,12.7],[185,21.5]]){
    circle(600,y,r,"#244758");
    c.save();c.beginPath();c.arc(600,y,r,0,Math.PI*2);c.clip();
    for(let j=-r;j<r;j+=2.6)line(577,y+j,625,y+j,"#bdc9bd",.68);
    path("M580 "+(y-r)+"h21l-14 "+(r*2)+"h-7Z","#ecf0dc45");c.restore();
    fill(blue,600-r-2,y-1.6,r*2+4,3.4);
  }
  for(let x=454;x<980;x+=12+random()*18){
    const h=18+random()*40;
    block(x,265,10+random()*19,h,"#567884","#304f5d",true);
  }
  fill("#4b6b73",230,263,750,5);
  // The water is printed in fine horizontal strokes and broken reflections.
  const river=c.createLinearGradient(0,268,0,360);
  river.addColorStop(0,"#c3d2cb");river.addColorStop(1,"#e8e9df");
  fill(river,0,water,980,94);
  c.save();c.globalAlpha=.28;
  for(let y=1;y<91;y+=1.5){
    const shift=Math.sin(y*3.4)*y*.13+(random()-.5)*y*.4;
    c.drawImage(canvas,0,2*(266-y*1.5),1960,3,shift,water+y,980,1.4);
  }
  c.restore();
  for(let j=0;j<2050;j++){
    const x=random()*980,y=water+92*random();
    const warm=(Math.abs(x-590)<(22+(y-water)*.55)*random());
    fill(warm?"#da654588":(random()>.48?"#49657748":"#fffdf5af"),x,y,random()*45+.6,random()*.92+.25);
  }
  // Cable-stayed bridge, receding towards the left bank.
  for(let x=158;x<980;x+=64){fill(blue,x,251,4,22);fill(blue,x-3,269,10,4);}
  for(const x of [409,887]){
    const scale=x===409?.8:1.22;
    const y=248-82*scale;
    for(let i=1;i<=13;i++){
      const y1=y+(13-i)*3.1*scale;
      line(x,y1,x-i*12*scale,249,blue,.73);line(x+7,y1,x+i*12*scale,249,blue,.73);
    }
    path("M"+(x-8)+" 270L"+(x+1)+" "+(y-5)+"h5l8 "+(275-y)+"h-5l-6 -70 -6 70Z",blue);
    fill(blue,x-13,267,31,7);
  }
  fill(blue,120,248,860,4.4);fill(blue,120,245,860,1);
  for(let x=140;x<980;x+=14)fill(blue,x,245,.8,4);
  for(let x=165;x<980;x+=98)line(x,254,x+14,264,mid,2);
  // Thin banks and boats in the foreground.
  path("M709 282Q763 273 782 269L819 258L980 248V290L808 283Z",blue);
  for(let x=804;x<987;x+=2.7)circle(x,259+random()*10-(x-810)*.075,random()*7,blue);
  function boat(x,y,s){
    c.save();c.translate(x,y);c.scale(s,s);
    path("M0 0L81 -1L72 6H13Z",blue);
    fill(blue,18,-6,45,6);fill(paper,25,-5,31,2.6);fill(blue,32,-14,1.3,13);
    fill("#c9432e",33,-14,7,4);
    line(13,7,142,6,"#fcf8ea",1.4);line(-8,9,66,9,mid,.6);c.restore();
  }
  boat(498,309,.87);boat(674,290,.49);boat(295,285,.52);
  function bird(x,y,s){
    c.save();c.translate(x,y);c.scale(s,s);
    path("M-11 -4Q-5 -5 0 0Q4 -6 11 -7Q5 -4 0 2Q-7 -4 -11 -4",blue);
    c.restore();
  }
  [[414,81,.97],[455,104,.68],[486,65,1.18],[509,81,.6],[372,98,.52],[694,68,.65],[710,57,.44]].forEach(p=>bird(...p));
  // A restrained paper grain keeps the print crisp even on high-density displays.
  const pixels=c.getImageData(0,0,canvas.width,canvas.height);
  const rgba=pixels.data;
  for(let i=0;i<rgba.length;i+=4){
    const noise=17*(random()-.5);
    if(!rgba[i+3]){rgba[i]=110;rgba[i+1]=105;rgba[i+2]=82;rgba[i+3]=random()*10;}
    else for(let j=0;j<3;j++)rgba[i+j]+=noise;
  }
  c.putImageData(pixels,0,0);
  panel.append(canvas);
})();
