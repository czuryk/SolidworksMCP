"""The part of tests/live_shape_placement.py: an ellipsoid turned and moved by a frame, its mirror, two bodies of their own."""
H=model.parameter('H',40)
Tilt=model.parameter('Tilt',.4,unit='ratio')
source=model.ellipsoid('Source',(.15*H,.225*H,.075*H),center=(.075*H,.1*H,.05*H))
placed=model.place('Placed',[source],frame=model.frame(origin=(H/2,H,H/3),rotation=(Tilt,-Tilt/2,Tilt*.75)))
model.mirror('Pair',[placed])
model.dome('Independent',.1*H,.06*H,center=(0,0,-H))
model.dome('Witness',.12*H,.05*H,center=(0,0,-1.5*H))
