import React from 'react';
import {Composition, CalculateMetadataFunction} from 'remotion';
import {SkyCaptions, SkyCaptionsProps} from './SkyCaptions';

// Length = the finished Short (pipeline.py passes durationInFrames from ffprobe).
const calculateMetadata: CalculateMetadataFunction<SkyCaptionsProps> = ({props}) => ({
  durationInFrames: Math.max(1, props.durationInFrames || 1),
});

export const RemotionRoot: React.FC = () => (
  <Composition
    id="SkyCaptions"
    component={SkyCaptions}
    calculateMetadata={calculateMetadata}
    durationInFrames={1}
    fps={30}
    width={1080}
    height={1920}
    defaultProps={{captions: [], captionFont: 'archivo', captionLook: 'outline', durationInFrames: 1}}
  />
);
